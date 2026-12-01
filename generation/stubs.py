"""LLM stub prompts, body parsing, validation, repair and fallback filling."""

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

from .constants import (
    DEFAULT_STUB_CONTEXT,
    FALLBACK_SEED,
    FALLBACK_TEMPERATURE,
    GENERATED_DIR,
    HINT_SEED,
    HINT_TEMPERATURE,
    METHOD_REPAIRS_NAME,
    STORE_CONTRACT,
)
from .context import primary_key_of


def fallback_prompt(requirements, errors):
    """The whole tiny program, asked for directly: there is no architecture."""
    lines = ["Write a single-file Python 3 program (standard library only)",
             "implementing these requirements:", "",
             requirements.strip(), ""]
    named = [e for e in (errors or []) if isinstance(e, dict) and e.get("name")]
    if named:
        lines.append("Registered application errors (define and raise them where fitting):")
        for error in named:
            base = error.get("base") if isinstance(error.get("base"), str) and error["base"].strip() else "Exception"
            description = (error.get("description") or "").strip()
            lines.append(f"- {error['name']}({base}): {description}")
        lines.append("")
    lines += ["Rules:",
              "- Output ONLY Python code: no fences, no prose before or after,",
              "  no bullet points, no explanations.",
              '- Include `def main():` and the `if __name__ == "__main__": main()` guard.',
              "- Type hints throughout.",
              "- Define application errors named by the requirements as Python",
              "  exception classes (subclasses of `Exception`); raise each where",
              "  the failure occurs, with a clear message.",
              "- Expected input, decoding and file errors must be caught at the",
              "  command boundary: print a concise `error: ...` message to stderr",
              "  and exit nonzero. Never let an expected error escape as a",
              "  traceback.",
              "",
              "Remember: your entire response must be Python code and nothing else."]
    return "\n".join(lines) + "\n"


def extract_code(text, keep_indent=False, open_fence=False):
    """The model's code: the ```python block when fenced, else the bare text.

    Told to emit bare code, the model usually obeys (cli_tool) but sometimes
    narrates first and fences second (hello) — taking the whole text then
    writes prose into app.py. A fenced block wins over surrounding prose; a
    ```python tag wins over a bare fence; bare text passes through for the
    caller to compile-check. `keep_indent` leaves the answer's own leading
    whitespace alone: a body fragment written in the shown module's style is
    a fragment still, and `.strip()` would cut only the first line's share —
    the filler then reads a stray deeper line and refuses a good answer.
    A single, unpaired fence line is dropped too: the prompt opens the
    block, the model usually just closes it, and a ``` line at indent 0
    would drag the body's base indent to zero the same way.

    `open_fence` is for the ask whose prompt ended with an open ``` block
    (the stub filler's). The answer then *starts* inside a fence and its
    first fence line closes the prompt's; a model that echoes the stub,
    closes the fence and only then reasons — Qwen3-4B does under raw
    completion — puts its body in a later block. The plain `findall` read
    that closing fence as the next block's opener and returned the prose
    between the two; `_continuation_block` keeps the answer's own last
    ```python block instead.
    """
    raw = text or ""
    stripped = raw.strip()
    if "```" not in raw:
        return raw if keep_indent else stripped
    if open_fence:
        block = _continuation_block(raw)
        if block is not None:
            return block if keep_indent else block.strip()
        source = raw if keep_indent else stripped
        return "\n".join(line for line in source.splitlines()
                         if not _FENCE_LINE.match(line))
    blocks = re.findall(r"```(?:python)?\s*\n(.*?)```", stripped, re.DOTALL)
    if blocks:
        for block in blocks:
            if block.strip():
                return block if keep_indent else block.strip()
        return ""
    # One unpaired fence: the prompt opened it (or the model opened one and
    # stopped). The fence line is packaging, never code.
    source = raw if keep_indent else stripped
    return "\n".join(line for line in source.splitlines()
                     if not _FENCE_LINE.match(line))


_FENCE_LINE = re.compile(r"^\s*```([A-Za-z0-9_+.-]*)\s*$")
_PYTHON_TAGS = ("python", "py", "python3")
_CODE_LINE = re.compile(
    r"^\s*(?:return|raise|yield|assert|pass|del|import|from|def|class|if|"
    r"elif|else|for|while|with|try|except|finally)\b"
    r"|^\s*[A-Za-z_][\w.\[\]'\"]*\s*[-+*/|&^%@]?=(?!=)")


def _is_stub_echo(text):
    """The model repeated the stub instead of replacing its raise.

    A stub echo contains `NotImplementedError` or a `def` line matching
    the stub pattern (method name + `raise NotImplementedError`).
    """
    if "NotImplementedError" in text:
        return True
    # Check for def line followed by NotImplementedError in the same block
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^\s*def \w+", line):
            # Check if the next few lines contain NotImplementedError
            block = "\n".join(lines[i:i+5])
            if "NotImplementedError" in block:
                return True
    return False


def _looks_like_code(text):
    """One keyword-led or assignment line is enough for a continuation body."""
    return any(_CODE_LINE.match(line) for line in text.splitlines())


def _fenced_blocks(lines, inside, tag=""):
    """`[(tag, lines)]` for the fenced regions in `lines`, from `inside` state."""
    blocks = []
    current = []
    for line in lines:
        match = _FENCE_LINE.match(line)
        if match:
            if inside:
                blocks.append((tag, current))
                current = []
                tag = ""
            else:
                tag = match.group(1)
            inside = not inside
            continue
        if inside:
            current.append(line)
    if inside:
        blocks.append((tag, current))
    return blocks


def _continuation_block(raw):
    """The body of an answer that starts inside the prompt's open fence.

    The first fence line decides how to read the rest: a tagged one
    (```` ```python ````) is the model opening its own block, a bare one is
    the model closing the prompt's. The text before it is the prompt's own
    region — the body when it is code, an echo when the model repeated the
    stub (the body then lives in the model's own last ```python block), and
    prose when it narrated (the fenced block wins, as everywhere else).
    """
    lines = raw.splitlines()
    first = next((index for index, line in enumerate(lines)
                  if _FENCE_LINE.match(line)), None)
    if first is None:
        return None
    region = "\n".join(lines[:first])
    if (region.strip() and not _is_stub_echo(region)
            and _looks_like_code(region)):
        return region
    opener = _FENCE_LINE.match(lines[first])
    blocks = _fenced_blocks(lines[first + 1:], bool(opener.group(1)),
                            opener.group(1))
    fenced = [(tag, "\n".join(lines_)) for tag, lines_ in blocks
              if tag and "\n".join(lines_).strip()]
    if fenced:
        python = [text for tag, text in fenced if tag in _PYTHON_TAGS]
        return python[-1] if python else fenced[-1][1]
    return region if region.strip() else None


def strip_code_fences(text):
    """Backward-compatible wrapper over `extract_code` (same contract)."""
    return extract_code(text)


# --- the model pass: bodies for what the emitter refused -------------------


STUB_FILES = ("repositories.py", "services.py")
STUB_PROMPT_BUDGET = 24000  # chars of module text one prompt may carry
# Modules a filled body may reach for. The ones the file already imports are
# left alone; the rest are added when the body's text actually uses them,
# so an accepted body never meets a NameError at its first call.
BODY_IMPORTS = ("calendar", "csv", "json", "os", "re", "math", "time", "io",
                "random", "string", "collections", "itertools", "functools",
                "decimal", "uuid", "datetime", "pathlib", "sqlite3")


def find_stub_spans(text):
    """`[(start, end, info)]` for every `raise NotImplementedError` stub.

    `start` is the docstring line when the emitted method has one — the
    filler rewrites its `[...]` work order — and `end` the closing line of
    the raise. `info` carries the class, the method's `def` line and the
    reason the emitter refused, so the prompt can state the exact hole.
    """
    lines = text.splitlines()
    spans = []
    cls = None
    def_line = None
    for index, line in enumerate(lines):
        if re.match(r"^class (\w+)", line):
            cls = line.split()[1].rstrip(":")
            def_line = None
            continue
        if re.match(r"^    def (\w+)", line):
            def_line = line.strip()
            continue
        if line != "        raise NotImplementedError(" or def_line is None:
            continue
        end = None
        reason = ""
        for offset in (1, 2):
            probe = lines[index + offset] if index + offset < len(lines) else ""
            if probe.strip().startswith('"') and probe.strip().endswith('")'):
                reason = probe.strip()[1:-2]
                end = index + offset
                break
        if end is None:
            continue
        start = index
        docstring = None
        if index and lines[index - 1].startswith('        """'):
            start = index - 1
            docstring = lines[index - 1]
        spans.append((start, end, {"cls": cls, "def": def_line,
                                   "reason": reason, "docstring": docstring}))
    return spans


def _stub_method(info):
    """The method name a stub span belongs to."""
    match = re.match(r"def (\w+)", info.get("def") or "")
    return match.group(1) if match else "?"


def load_method_repairs(output_dir):
    """Complaints for reviewed LLM body repairs, keyed by holder/method."""
    try:
        with open(os.path.join(output_dir, METHOD_REPAIRS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {}
    records = payload.get("repairs") if isinstance(payload, dict) else None
    repairs = {}
    for record in records or []:
        if not isinstance(record, dict):
            continue
        holder = record.get("holder")
        method = record.get("method")
        if isinstance(holder, str) and isinstance(method, str):
            repairs[(holder, method)] = record
    return repairs


def load_previous_generated(out_dir):
    """The generated stub modules already on disk, before this run overwrites them."""
    target = os.path.join(out_dir, GENERATED_DIR)
    files = {}
    for filename in STUB_FILES:
        path = os.path.join(target, filename)
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as handle:
                files[filename] = handle.read()
    return files


def reviewed_bodies(files):
    """`{(filename, class, method): (docstring, body_lines)}` for tagged bodies.

    A body that a previous run tagged `llm-written` has been read or run at
    least once; the mechanical emitter is allowed to evolve underneath it
    (new imports, new CRUD helpers), but regenerating must not silently throw
    a reviewed answer away. Only exact method labels are cached; a method the
    emitter now handles mechanically is not overwritten.
    """
    found = {}
    for filename in STUB_FILES:
        text = files.get(filename)
        if not isinstance(text, str):
            continue
        lines = text.splitlines()
        cls = None
        index = 0
        while index < len(lines):
            class_match = re.match(r"^class (\w+)", lines[index])
            if class_match:
                cls = class_match.group(1)
                index += 1
                continue
            method_match = re.match(r"^    def (\w+)\(", lines[index])
            if not method_match or cls is None:
                index += 1
                continue
            method = method_match.group(1)
            docstring = None
            cursor = index + 1
            if cursor < len(lines) and lines[cursor].lstrip().startswith('"""'):
                docstring = lines[cursor]
                cursor += 1
            body = []
            while cursor < len(lines):
                line = lines[cursor]
                if line.strip() and not line.startswith("        "):
                    break
                body.append(line[8:] if line.startswith("        ") else line)
                cursor += 1
            while body and not body[-1].strip():
                body.pop()
            if docstring and "llm-written by" in docstring:
                found[(filename, cls, method)] = (docstring, body)
            index = max(cursor, index + 1)
    return found


def _spliced_reviewed(text, start, end, info, cached):
    """Replace one fresh stub with a reviewed body, keeping its original tag.

    The docstring is generated from the current contract; the body is the
    reviewed part. A description corrected after the review (a live
    `renew_membership` still said "toggling" after the contract changed it
    to set `True`) must reach the reused method, so the fresh stub's
    docstring wins and only the `[llm-written ...]` tag is carried over.
    """
    docstring, body = cached
    fresh = info.get("docstring")
    if fresh:
        indent = fresh[:len(fresh) - len(fresh.lstrip())]
        current = fresh.strip()
        current = re.sub(r'\s*\[[^\]]*\]"""\s*$', '"""', current)
        current = current[:-3].rstrip()
        match = re.search(r"\[llm-written by [^\]]*\]", docstring or "")
        if match and "llm-written by" not in current:
            current = f"{current} {match.group(0)}"
        replacement = [f'{indent}{current}"""']
    else:
        replacement = [docstring] if docstring else []
        if not replacement and info.get("docstring"):
            replacement.append(info["docstring"])
    replacement.extend("        " + line if line.strip() else ""
                       for line in body)
    lines = text.splitlines()
    candidate = "\n".join(lines[:start] + replacement + lines[end + 1:])
    if text.endswith("\n"):
        candidate += "\n"
    return candidate


def reuse_reviewed_bodies(files, previous):
    """Re-splice reviewed LLM bodies into the freshly emitted stubs.

    Returns `[(label, status, note)]`: `reused` for a matching body, `kept`
    when a cached body no longer compiles against the new module. This is a
    preservation step, not generation: it never invents a body and never
    changes one that the current emitter made mechanical.
    """
    cache = reviewed_bodies(previous)
    if not cache:
        return []
    rows = []
    for filename in STUB_FILES:
        text = files.get(filename)
        if not isinstance(text, str):
            continue
        labels = [f"{info['cls']}.{_stub_method(info)}"
                  for _start, _end, info in find_stub_spans(text)]
        for label in reversed(labels):
            current = next(
                (found for found in find_stub_spans(text)
                 if f"{found[2]['cls']}.{_stub_method(found[2])}" == label),
                None)
            if current is None:
                continue
            _start, _end, info = current
            cached = cache.get((filename, info["cls"], _stub_method(info)))
            if cached is None:
                continue
            candidate = _spliced_reviewed(text, _start, _end, info, cached)
            candidate, added = _add_imports(candidate, "\n".join(cached[1]))
            try:
                compile(candidate, filename, "exec")
            except SyntaxError as error:
                rows.append((label, "kept",
                             f"the reviewed body no longer compiles ({error.msg})"))
                continue
            text = candidate
            note = "reviewed body preserved"
            if added:
                note += "; added import " + ", ".join(added)
            rows.append((label, "reused", note))
        files[filename] = text
    return rows


def _split_signature(text):
    """Split a parameter list at top-level commas only.

    `Union[str, int]` carries a comma the naive split cuts inside,
    leaving a bogus `int]` parameter behind.
    """
    parts, depth, current = [], 0, ""
    for char in text:
        if char in "[({":
            depth += 1
        elif char in "])}":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return parts


def _stub_params(info):
    """The stub's parameter names, `self` out — the body must use them."""
    match = re.match(r"def \w+\(([^)]*)\)", info.get("def") or "")
    if not match:
        return []
    names = []
    for piece in _split_signature(match.group(1)):
        name = piece.strip().split(":")[0].split("=")[0].strip()
        if name and name != "self" and not name.startswith("*"):
            names.append(name)
    return names


def _stub_parameter_optional(info, wanted):
    """True when the stub's signature gives `wanted` a default value."""
    match = re.match(r"def \w+\(([^)]*)\)", info.get("def") or "")
    if not match:
        return False
    for piece in _split_signature(match.group(1)):
        name = piece.strip().split(":")[0].split("=")[0].strip()
        if name == wanted:
            return "=" in piece
    return False


def _first_model(annotation):
    """`models.X` from an annotation, or None for plain types."""
    match = re.search(r"models\.(\w+)", annotation or "")
    return match.group(1) if match else None


def _direct_model(annotation):
    """The model a return annotation names, or None for a container.

    A `List[models.Book]` variable is a list, not a Book: typing it as a
    Book would make `rows.title` look valid and `rows[0].title` invisible.
    `Optional[models.Member]` and `models.Book | None` are one object.
    """
    if not annotation or re.search(
            r"\b(?:List|list|Dict|dict|Set|set|Tuple|tuple|Iterable|"
            r"Iterator|Sequence)\s*\[", annotation):
        return None
    return _first_model(annotation)


def _return_annotation(info):
    """The stub's own return annotation as written, or an empty string."""
    match = re.match(r"def \w+\([^)]*\)\s*->\s*(.+?):?$",
                     info.get("def") or "")
    return match.group(1).strip() if match else ""


def _declared_return(info):
    """The `models.X` a stub's own `-> ...` names, or None."""
    return _first_model(_return_annotation(info))


def _clip_module(text, cls, budget):
    """The module text, or its header plus the stub's own class when huge.

    The module is the API reference; trimming it in the middle would show
    a half-finished body as if it were the pattern to imitate. One class
    over budget at least keeps the stub's own class whole.
    """
    if len(text) <= budget:
        return text
    lines = text.splitlines()
    header = []
    for line in lines:
        if re.match(r"^class ", line):
            break
        header.append(line)
    block, inside = [], False
    for line in lines:
        if re.match(r"^class ", line):
            inside = line.split()[1].rstrip(":") == cls
        if inside:
            block.append(line)
    return "\n".join(header + [""] + block)[:budget]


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
        operators = "`, `".join(STORE_CONTRACT.criteria_operators)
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
            f"{STORE_CONTRACT.text_search}",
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


def _clean_body(text):
    """Extract the function body from a complete function definition, or
    handle the legacy body-only format.

    New format (preferred): model writes complete function with `def`.
    Legacy format: model writes only body lines (no `def` line).
    """
    # Use keep_indent=True to preserve original indentation for legacy format
    code = extract_code(text, keep_indent=True, open_fence=True)
    # A small model sometimes prefixes the body with the prompt's formatting
    # instruction (`8 spaces:`, `8 spaces indent required:`) inside the
    # fence. That is not code and makes every repair fail as invalid syntax.
    code = re.sub(
        r"(?im)^\s*(?:use\s+)?\d+\s*[-\s]\s*spaces?"
        r"(?:\s+indent(?:ation)?)?(?:\s+required)?\s*:\s*$\n?",
        "", code)
    if not code.strip():
        return []
    
    # Try to parse as a complete function first
    try:
        tree = ast.parse(code)
    except SyntaxError:
        tree = None
    
    func = None
    if tree:
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                func = node
                break
    
    if func:
        # New format: complete function with def line
        code_lines = code.splitlines()
        body_start = func.lineno
        body_end = getattr(func, 'end_lineno', len(code_lines))
        body_source = code_lines[body_start - 1:body_end]
        if not body_source:
            return []
        body_lines = body_source[1:]  # skip def line
        # Strip leading docstring if present (AST path)
        while body_lines and re.match(r'^\s*("""|\'\'\')', body_lines[0].lstrip()):
            opener = body_lines.pop(0)
            # Single-line docstring?
            if re.search(r'("""|\'\'\')', opener[opener.find('"""')+3:] if '"""' in opener else opener[opener.find("'''")+3:]):
                continue
            # Multi-line docstring: find closing triple quotes
            while body_lines and not re.search(r'("""|\'\'\')', body_lines[0]):
                body_lines.pop(0)
            if body_lines:
                body_lines.pop(0)  # remove closing line
    else:
        # Legacy format: body lines only (no def line), but may have
        # a leading def line/docstring that AST couldn't parse (e.g. fences in middle).
        body_lines = [line for line in code.splitlines() if line.strip() or True]
        # Remove leading/trailing empty lines
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()
        # Strip leading def line if present (model echoed the stub)
        if body_lines and re.match(r'^\s*def\s+\w+\s*\(', body_lines[0]):
            body_lines.pop(0)
        # Strip leading docstring if present
        while body_lines and re.match(r'^\s*("""|\'\'\')', body_lines[0].lstrip()):
            opener = body_lines.pop(0)
            # If the opener line also contains closing quotes, we're done
            if re.search(r'("""|\'\'\')', opener[opener.find('"""')+3:] if '"""' in opener else opener[opener.find("'''")+3:]):
                # Single-line docstring, already removed
                continue
            # Multi-line docstring: find closing triple quotes
            while body_lines and not re.search(r'("""|\'\'\')', body_lines[0]):
                body_lines.pop(0)
            if body_lines:
                body_lines.pop(0)  # remove closing line
        # Remove deliberation after a lone closing fence (model reasoning after code)
        # Find first lone ``` line and drop everything after it
        for i, line in enumerate(body_lines):
            if re.match(r'^\s*```', line.strip()):
                body_lines = body_lines[:i]
                break
        # Remove fence lines
        body_lines = [line for line in body_lines if not re.match(r'^\s*```', line)]
    
    if not body_lines:
        return []
    
    # Dedent to minimum indent among body lines
    indents = [len(line) - len(line.lstrip(" ")) for line in body_lines if line.strip()]
    if not indents:
        return []
    # Body-only answers sometimes put the first statement at column 0 (or
    # one level shallower) while the rest of the body keeps the def's base
    # indent. Trimming by the minimum column then leaves the first `if`
    # body at the base, and the module does not compile. The outlier is
    # the first line, not the base: add the missing base to the leading
    # line(s) at that shallow column, dedent by the rest's base, and keep
    # the result only when it parses. A correct body whose whole content
    # is nested under its first line (e.g. a lone `for`) fails that parse
    # and falls back to the minimum column unchanged.
    #
    # A live `search_books_by_title_author_isbn` answer was internally
    # inconsistent instead: `return []` and the statements after it were
    # all at the rest's base, so no single re-base made both the `if` body
    # and the following statements correct. That answer parses after the
    # fallback but leaves every later statement dead inside the `if`;
    # `_body_complaints` refuses it as unreachable rather than accepting
    # a body whose whole search only runs for an empty query.
    def dedent_at(lines, trim):
        cut_lines = []
        for line in lines:
            if not line.strip():
                cut_lines.append("")
                continue
            indent = len(line) - len(line.lstrip(" "))
            cut = trim if indent >= trim else 0
            cut_lines.append(line[cut:])
        return cut_lines

    def compiles(lines):
        source = "def _body():\n" + "\n".join(
            ("    " + line) if line.strip() else "" for line in lines)
        try:
            compile(source, "<body>", "exec")
        except SyntaxError:
            return False
        return True

    trim = min(indents)
    rest = indents[1:]
    if rest and indents[0] < min(rest):
        base = min(rest)
        missing = base - indents[0]
        shifted = list(body_lines)
        for index, line in enumerate(body_lines):
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent != indents[0]:
                break
            shifted[index] = " " * missing + line
        candidate = dedent_at(shifted, base)
        if compiles(candidate):
            return candidate
    result = dedent_at(body_lines, trim)
    
    return result

def _answer_continued(text):
    """True when an answer keeps talking after its first code block.

    The ask ends with an open fence, so a compliant answer is body lines
    and one closing fence. A model that deliberates writes a draft, closes
    the fence, then reasons and offers another body; `_clean_body` sees
    only the first block, so landing it would accept a body the model was
    itself about to correct. A live `return_book` answer did exactly this:
    the accepted draft set the return date to the due date and skipped the
    copy increment, while the model's final block had both right.
    """
    lines = (text or "").splitlines()
    first = next((index for index, line in enumerate(lines)
                  if line.strip().startswith("```")), None)
    if first is None:
        return False
    if all(not line.strip() for line in lines[:first]):
        close = next((index for index in range(first + 1, len(lines))
                      if lines[index].strip().startswith("```")), None)
    else:
        # The prompt supplied the opening fence; this is its close.
        close = first
    if close is None:
        return False
    return any(line.strip() for line in lines[close + 1:])


def _raised_by_repository(files, raised_name):
    """True when a generated repository create can raise this error itself."""
    if not raised_name or not files:
        return False
    repositories = files.get("repositories.py") or ""
    return raised_name in repositories


def _permits_post_write_raise(requirement, contract, raised_name):
    """A requirement that says \"after insertion\" wants the row kept.

    The generic create-before-raise rule protects the usual case: a refused
    operation must not have stored its record. When the requirement itself
    asks for the check after the insert (a budget check that must include the
    new expense), the stored record is the intended outcome, so a raise the
    contract did not declare as a precondition may follow the create.
    """
    if not re.search(
            r"\bafter\s+(?:the\s+)?(?:insert(?:ion)?|creat(?:e|ion)|"
            r"sav(?:e|ing)|add(?:ing)?)\b",
            requirement or "", re.IGNORECASE):
        return False
    errors = {_last_name(item.get("error"))
              for item in (contract or {}).get("preconditions") or []
              if isinstance(item, dict) and item.get("error")}
    if raised_name in errors:
        return False
    # Only the error the clause is about may follow the write. The clause
    # names it in words (`budget exceeded`, `expense not found`); a plain
    # `ValueError` from input validation does not share a word and stays a
    # normal pre-write refusal.
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", raised_name or "")
    error_tokens = {token for token in re.findall(r"[a-z]{4,}",
                                                   spaced.lower())}
    error_tokens -= {"error", "exception"}
    if not error_tokens:
        return False
    # Read the clause around the after-insert phrase, not the whole
    # requirement. `add_expense` says the *budget* check runs after the insert
    # and also says the *category* must exist before it; the category error is
    # a pre-write refusal even though both words occur in the same requirement.
    for match in re.finditer(
            r"\bafter\s+(?:the\s+)?(?:insert(?:ion)?|creat(?:e|ion)|"
            r"sav(?:e|ing)|add(?:ing)?)\b",
            requirement or "", re.IGNORECASE):
        start = max(0, match.start() - 120)
        end = min(len(requirement), match.end() + 120)
        clause = requirement[start:end].lower()
        if error_tokens & set(re.findall(r"[a-z]{4,}", clause)):
            return True
    return False


def _last_code_block(text):
    """The final fenced block in a deliberating answer, or None.

    The first block is the draft the model was about to correct; the last
    fenced block is the answer it arrived at (the live `return_book`
    transcript ended with `Final answer:` and a complete body). Taking the
    last pair of fence lines avoids the parity shift a stray closing fence
    at the start causes for a block-matching regex.
    """
    lines = (text or "").splitlines()
    fences = [index for index, line in enumerate(lines)
              if line.strip().startswith("```")]
    if len(fences) < 2:
        return None
    return "\n".join(lines[fences[-2] + 1:fences[-1]])


def _raised_name(node):
    """The exception name in a raise statement, for the complaint."""
    exc = node.exc
    if isinstance(exc, ast.Call):
        exc = exc.func
    if isinstance(exc, ast.Attribute):
        return exc.attr
    if isinstance(exc, ast.Name):
        return exc.id
    return "an exception"


def _block_chain(node, parents):
    """The statement blocks that enclose `node`, outermost first.

    A write in an ancestor block runs before a raise in a nested block;
    a write in one branch of an `if` does not run in the other branch.
    The chain keeps that distinction: `(If, body)` and `(If, orelse)`
    differ, so the create in an `else` is not blamed for the raise in the
    `if`.
    """
    chain, child = [], node
    while child in parents:
        parent = parents[child]
        branch = None
        for name in ("body", "orelse", "finalbody"):
            block = getattr(parent, name, None)
            if isinstance(block, list) and child in block:
                branch = name
                break
        if branch is None and child in getattr(parent, "handlers", []):
            branch = "handlers"
        if branch is not None:
            chain.append((id(parent), branch))
        child = parent
    chain.reverse()
    return chain


def _in_nested_function(node, parents):
    """Whether `node` sits inside a function defined within the body."""
    functions, child = 0, node
    while child in parents:
        parent = parents[child]
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.Lambda)):
            functions += 1
        child = parent
    return functions > 1


def _module_names(text):
    """Class attributes and methods: the `self.<name>` a body may touch."""
    names = {"_store", "_repos"}
    for line in text.splitlines():
        match = re.match(r"^    (?:def )?(\w+)", line)
        if match:
            names.add(match.group(1))
    return names


def _module_bindings(text):
    """Names the module itself defines: imports, classes, defs, constants.

    The mirror of `_module_names` for bare names: a body reading a name
    that is neither a parameter, a local, an import nor a module-level
    definition is a NameError waiting to happen.  The prompt-side module
    text can be a truncated tail (the context was full), so a syntax error
    must degrade to the regex names rather than abort generation before the
    already-mechanical files are written.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        lines = text.splitlines()
        for _ in range(min(8, len(lines))):
            lines = lines[:-1]
            try:
                tree = ast.parse("\n".join(lines))
                break
            except SyntaxError:
                continue
        else:
            return _module_names(text)
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) \
                else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
    return names


def _class_names(text):
    """The `class ...` names a module defines."""
    return {match.group(1) for match in
            re.finditer(r"^class (\w+)", text or "", re.M)}


def _model_fields(text):
    """`Entity(field: type, ...)` lines from the emitted models module.

    Field names alone left the shape to guessing: a live body stored a
    `datetime` into a string field and another sliced a value that was
    not a string. The emitted annotation tells the two apart.
    """
    classes = []
    for line in (text or "").splitlines():
        match = re.match(r"^class (\w+)", line)
        if match:
            classes.append((match.group(1), []))
            continue
        match = re.match(r"^    (\w+):\s*(.+?)\s*=", line)
        if match and classes:
            classes[-1][1].append(f"{match.group(1)}: {match.group(2)}")
            continue
        match = re.match(r"^    (\w+):", line)
        if match and classes:
            classes[-1][1].append(match.group(1))
    return [f"{name}({', '.join(fields)})" for name, fields in classes]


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
        lines.append(f"- `self._store` reads return {STORE_CONTRACT.read_shape}:")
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
        lines.append(f"- The store {STORE_CONTRACT.date_read}.")
        lines.append(f"  It {STORE_CONTRACT.date_write}. Compare a typed")
        lines.append("  date field with `datetime.date.today()` or")
        lines.append("  `datetime.datetime.now()` directly; store a")
        lines.append("  date/datetime (or its `.isoformat()`) back.")
        if filename != "services.py":
            lines.append(f"- {STORE_CONTRACT.mutation}.")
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
        lines.append(f"- `self._store` reads return {STORE_CONTRACT.read_shape}:")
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
        lines.append(f"- The store {STORE_CONTRACT.date_read} and")
        lines.append(f"  {STORE_CONTRACT.date_write}. Compare a typed date")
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


def _store_call_complaints(tree, info, module_text, files):
    """Reject a store call the generated `Store` cannot execute.

    A live `close_loan` body called `self._store.update("Book", self.PK,
    book)`: `update` also needs the record key and the changed values, and a
    Book's key is `id`, not the Loan repository's `self.PK`.  Both are
    signature facts from the generated modules, not domain guesses.
    """
    signatures = _store_signatures(files.get("store.py") or "")
    if not signatures:
        return []
    current = _class_constants(module_text, info.get("cls"))
    primary_keys = _schema_primary_keys(files)
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Attribute)
                and isinstance(node.func.value.value, ast.Name)
                and node.func.value.value.id == "self"
                and node.func.value.attr == "_store"):
            continue
        name = node.func.attr
        signature = signatures.get(name)
        if signature is None:
            continue
        provided = len(node.args)
        keywords = {keyword.arg for keyword in node.keywords
                    if keyword.arg is not None}
        starred = any(keyword.arg is None for keyword in node.keywords)
        missing = [param for index, param in enumerate(signature["names"])
                   if index >= provided and index < signature["required"]
                   and param not in keywords]
        if missing and not starred:
            found.append(
                f"calls `self._store.{signature['display']}` but supplies "
                f"{provided} positional argument(s); missing "
                f"{', '.join(missing)}")
            continue
        if not signature["varargs"] and not starred \
                and provided > signature["total"]:
            found.append(
                f"calls `self._store.{signature['display']}` with {provided} "
                f"positional arguments; it accepts at most {signature['total']}")
            continue
        if name not in ("get", "update", "delete") or not node.args:
            continue
        entity_arg = node.args[0]
        if not (isinstance(entity_arg, ast.Constant)
                and isinstance(entity_arg.value, str)):
            continue
        entity = entity_arg.value
        target_key = primary_keys.get(entity)
        if not target_key:
            continue
        pk_arg = node.args[1] if len(node.args) > 1 else next(
            (keyword.value for keyword in node.keywords
             if keyword.arg == "pk_name"), None)
        pk_value = None
        if isinstance(pk_arg, ast.Constant) and isinstance(pk_arg.value, str):
            pk_value = pk_arg.value
        elif (isinstance(pk_arg, ast.Attribute)
              and isinstance(pk_arg.value, ast.Name)
              and pk_arg.value.id == "self"):
            pk_value = current.get(pk_arg.attr)
        if pk_value is not None and pk_value != target_key:
            found.append(
                f"uses {pk_value!r} as the key field for {entity!r}, whose "
                f"primary key is {target_key!r}; use {target_key!r}")
    return found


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
            f"- `self._store` reads return {STORE_CONTRACT.read_shape}:",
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
            f"  {STORE_CONTRACT.date_read}. It",
            f"  {STORE_CONTRACT.date_write}. Compare a typed date field",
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
                f"- {STORE_CONTRACT.mutation}.",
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


def _body_refusal(body, module_names, store_names, model_names=frozenset(),
                  error_names=frozenset()):
    """Why this answer may not replace a stub, or None when it may.

    Compilation is checked by the caller; this catches the ways a
    compiling body still cannot work: the model kept the refusal, imported
    a module outside the prompt's allowed list, or invented an API surface
    the module, store, models or errors never defined (`self.helper`,
    `self._store.frobnicate`, `models.date_today`,
    `errors.BookUnavailableError`).
    """
    if not body or all(not line.strip() for line in body):
        return "the model returned nothing"
    text = "\n".join(body)
    if "NotImplementedError" in text:
        return "the model kept it unimplemented"
    for match in re.finditer(r"^\s*(?:from\s+([\w.]+)|import\s+([\w.]+))",
                             text, re.M):
        module = (match.group(1) or match.group(2)).split(".")[0]
        if module not in BODY_IMPORTS:
            return (f"imports `{module}`, which is not one of the modules "
                    "the prompt allows")
    unknown = sorted({name for name in re.findall(r"self\.(\w+)", text)
                      if name not in module_names})
    if unknown:
        return f"calls self.{unknown[0]}, which the module does not define"
    invented = sorted({name for name in re.findall(r"self\._store\.(\w+)", text)
                       if name not in store_names})
    if invented:
        return (f"calls self._store.{invented[0]}, which the store does not "
                "define")
    invented = sorted({name for name in re.findall(r"\bmodels\.(\w+)", text)
                       if name not in model_names})
    if invented:
        return f"calls models.{invented[0]}, which models.py does not define"
    invented = sorted({name for name in re.findall(r"\berrors\.(\w+)", text)
                       if name not in error_names})
    if invented:
        return f"calls errors.{invented[0]}, which errors.py does not define"
    return None


def _field_map(text):
    """`{class: [field, ...]}` from the emitted models module."""
    mapping = {}
    for entry in _model_fields(text):
        name, _, fields = entry.partition("(")
        mapping[name.strip()] = [
            piece.split(":")[0].strip()
            for piece in fields.rstrip(")").split(",") if piece.strip()]
    return mapping


def _call_owner(node, current_cls=None):
    """The class whose method `node` calls, when the receiver names one.

    Service bodies call `self._repos['LoanRepository'].read_one(...)`; the
    repository key is the owner. A plain `self.read_one(...)` belongs to the
    module's own class. When neither is available the caller falls back to a
    method-name lookup.
    """
    if (isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "_repos"):
        index = node.slice
        if isinstance(index, ast.Constant) and isinstance(index.value, str):
            return index.value
    if isinstance(node, ast.Name) and node.id == "self":
        return current_cls
    return None


def _method_returns(*texts):
    """`({(owner, method): annotation}, {method: annotation})` from source.

    Repository interfaces share method names (`read_one` exists on every
    repository), so a bare name cannot say whether `read_one` returns a Book,
    a Member or a Loan. The owner/method key is exact; the name key is only the
    fallback for source that has no class context.
    """
    by_owner, by_name = {}, {}
    for text in texts:
        if not text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                annotation = ast.unparse(item.returns) if item.returns else ""
                by_owner[(node.name, item.name)] = annotation
                by_name.setdefault(item.name, annotation)
    return by_owner, by_name


def _target_names(target):
    """The plain names a comprehension target binds (`for k, v in ...`)."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names = []
        for element in target.elts:
            names.extend(_target_names(element))
        return names
    return []


_STATE_VERBS = {
    "confirm": "confirmed", "cancel": "cancelled", "ship": "shipped",
    "complete": "completed", "approve": "approved", "reject": "rejected",
    "close": "closed", "open": "opened", "activate": "active",
    "deactivate": "inactive", "archive": "archived",
    "restore": "restored", "publish": "published",
    "unpublish": "unpublished", "suspend": "suspended",
}


def _state_transition_complaints(tree, info, files):
    """A state-verb service body must store the entity's new state.

    `confirm_order` reserves stock and creates an invoice, but a live body
    stopped there and left the order pending.  The method name states a
    transition and the model has a status field, so the missing write is a
    contract violation, not a domain guess.  The body may store it through a
    repository `update(..., status=...)`, a directly named update method, or
    a field assignment; only a body with none of those is refused.
    """
    if info.get("file") != "services.py":
        return []
    name = _stub_method(info)
    tokens = [token for token in re.split(r"[^a-z0-9]+", name.lower())
              if token]
    verb = next((token for token in tokens if token in _STATE_VERBS), None)
    if verb is None:
        return []
    noun = "".join(token for token in tokens
                   if token != verb and token not in ("by", "id", "the"))
    fields = _field_map(files.get("models.py") or "")
    model = None
    for cls in fields:
        flat = normalize(cls)
        if flat and (normalize(noun).endswith(flat) or flat in normalize(noun)):
            if model is None or len(flat) > len(normalize(model)):
                model = cls
    if model is None:
        return []
    state_field = next((field for field in fields[model]
                        if normalize(field) in ("status", "state")), None)
    if state_field is None:
        return []
    wanted = normalize(state_field)
    updated = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (isinstance(target, ast.Attribute)
                        and normalize(target.attr) == wanted):
                    updated = True
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if normalize(func.attr) in (
                f"update{wanted}", f"set{wanted}", f"change{wanted}"):
            updated = True
        if func.attr != "update":
            continue
        if any(keyword.arg and normalize(keyword.arg) == wanted
               for keyword in node.keywords):
            updated = True
    if updated:
        return []
    expected = _STATE_VERBS[verb]
    return [f"the method name says `{verb}`, so `{model}.{state_field}` must "
            f"become `{expected!r}`, but the body never stores "
            f"`{state_field}`; add the repository update after the other "
            "writes"]


def _body_complaints(body, info, module_text, references_text, files,
                     requirement="", contract=None, judge=None):
    """The contract violations the refusal regexes cannot see.

    The prompt's API section is a contract: it lists each model's fields,
    the module's own names, the imports a body may gain and each method's
    declared return type. A body that breaks one of those facts compiles
    and still cannot work — a live body read a field the model lacks,
    another indexed `dict.keys()[i]`, another never used a parameter, and
    two returned the wrong dataclass. A repository read carries its type
    too; changes to a read instance must reach an `update_*` call or the
    store keeps the old record. Those checks are domain-neutral.

    The same function checks the human-confirmed method contract when one
    is present: the named fields are written, the named create/write calls
    exist, the named error is raised, and a forbidden field-to-field
    assignment does not appear. The domain names all come from the record;
    this module only knows effects, calls, raises and fields. The generic
    create-before-raise and update-before-create checks remain independent
    of any contract because they describe a safe write order for every
    application. Each complaint names the fact, so the repair ask can quote
    it and the second answer can be a correction instead of a guess.
    """
    params = _stub_params(info)
    source = ("def _wrapped(" + ", ".join(["self"] + params) + "):\n") \
        + "\n".join(("    " + line if line.strip() else "")
                    for line in body)
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return [f"the body does not compile ({error.msg})"]
    module_names = _module_bindings(module_text)
    bound, loads = {}, {}
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Store):
                names.append(node.id)
            elif isinstance(node.ctx, ast.Load):
                loads[node.id] = min(loads.get(node.id, 10 ** 9),
                                     node.lineno)
        elif isinstance(node, (ast.Lambda, ast.FunctionDef,
                               ast.AsyncFunctionDef)):
            args = node.args
            names += [arg.arg for arg in (*args.posonlyargs, *args.args,
                                          *args.kwonlyargs)]
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                               ast.GeneratorExp)):
            # A comprehension binds its targets before its first use: in a
            # dict comprehension the key expression is read while the
            # `for` clause that binds the name is further down, so the
            # target counts as bound where the comprehension starts.
            for generator in node.generators:
                names += _target_names(generator.target)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            names += [item.optional_vars.id for item in node.items
                      if isinstance(item.optional_vars, ast.Name)]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names += [alias.asname or alias.name.split(".")[0]
                      for alias in node.names]
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.append(node.name)
        for name in names:
            bound[name] = min(bound.get(name, 10 ** 9), node.lineno)
    known = (set(params) | {"self"} | module_names | set(BODY_IMPORTS)
             | set(bound) | set(dir(builtins)))
    found = []
    found.extend(_store_call_complaints(tree, info, module_text, files))
    found.extend(_state_transition_complaints(tree, info, files))
    text = "\n".join(body)
    unresolved_comment = re.compile(
        r"\b(?:TODO|FIXME|XXX)\b"
        r"|\b(?:this|that|the call|the result|the expression)\s+"
        r"(?:is|was)\s+(?:incorrect|wrong|invalid)\b"
        r"|\b(?:wrong|incorrect)\s+(?:field|method|call|value|result)\b"
        r"|\b(?:should be fixed|needs? to be fixed|must be corrected)\b",
        re.I)
    try:
        comments = [token.string for token in tokenize.generate_tokens(
            io.StringIO(source).readline) if token.type == tokenize.COMMENT]
    except (IndentationError, tokenize.TokenError):
        comments = []  # the parser above already reports malformed bodies
    for comment in comments:
        if unresolved_comment.search(comment):
            found.append(
                "contains an unresolved reasoning comment; resolve the note "
                "in code or remove it before accepting the body")
            break
    terminal = (ast.Return, ast.Raise, ast.Break, ast.Continue)
    lines = source.splitlines()
    for node in ast.walk(tree):
        for attribute in ("body", "orelse", "finalbody"):
            block = getattr(node, attribute, None)
            if not isinstance(block, list):
                continue
            for position, statement in enumerate(block[:-1]):
                if not isinstance(statement, terminal):
                    continue
                following = block[position + 1]
                snippet = ""
                if 0 < following.lineno <= len(lines):
                    snippet = lines[following.lineno - 1].strip()[:60]
                found.append(
                    f"has code after `{type(statement).__name__.lower()}`"
                    + (f" (`{snippet}`)" if snippet else "")
                    + " that can never run; check the indentation of the "
                    "lines after it")
                break
    if re.search(r"\.(?:keys|values|items)\(\)\s*\[", text):
        found.append("indexes a dict view (`dict.keys()[i]` is not "
                     "subscriptable); wrap it in `list(...)` or iterate")
    for name in sorted(set(loads) - known):
        found.append(f"uses `{name}`, which neither the module nor the "
                     "body binds")
    returns_bool = _return_annotation(info).strip().lower() in (
        "bool", "boolean", "bool | none", "optional[bool]")
    for param in params:
        if param not in loads and not (returns_bool
                                        and _stub_parameter_optional(info, param)):
            # A boolean validation body may legitimately ignore optional
            # metadata (`description`, audit timestamps) while checking the
            # fields it was written for. A required input, or an optional input
            # of a method that returns a value, is still a contract miss.
            found.append(f"parameter `{param}` is never used in the body")
    fields = _field_map(files.get("models.py") or "")
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    owner_returns, returns = _method_returns(
        module_text, references_text or "")
    typed, sequence_typed, read_names = {}, {}, set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)):
            continue
        name = node.targets[0].id
        func = node.value.func
        cls = None
        sequence_cls = None
        if (isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "models"
                and func.attr in fields):
            cls = func.attr
        elif isinstance(func, ast.Attribute):
            store_call = (
                isinstance(func.value, ast.Attribute)
                and func.value.attr == "_store"
                and isinstance(func.value.value, ast.Name)
                and func.value.value.id == "self")
            owner = _call_owner(func.value, info.get("cls"))
            annotation = (None if store_call
                          else owner_returns.get((owner, func.attr))
                          if owner else None)
            if annotation is None and not store_call:
                # A bare method-name fallback is only safe for a repository
                # call. `record = self._store.update(...)` returns a dict, but
                # the fallback mapped it to whichever repository happens to
                # define `update` and then refused the earlier
                # `record.get(...)` as a missing model field.
                annotation = returns.get(func.attr)
            cls = _direct_model(annotation or "")
            sequence_cls = (
                _first_model(annotation or "")
                if re.search(r"\b(?:List|list|Set|set|Tuple|tuple|Iterable|"
                             r"Iterator|Sequence)\s*\[", annotation or "")
                else None)
            if cls and not (func.attr in ("create", "update")
                            or func.attr.startswith(("create_", "update_"))):
                read_names.add(name)
        if cls:
            typed[name] = cls
        elif sequence_cls:
            sequence_typed[name] = sequence_cls

    def expression_model(expression):
        """The model class carried by an object or iterable expression."""
        if isinstance(expression, ast.Name):
            return typed.get(expression.id) or sequence_typed.get(expression.id)
        if isinstance(expression, (ast.ListComp, ast.SetComp,
                                   ast.GeneratorExp)):
            return expression_model(expression.elt)
        if isinstance(expression, ast.Call):
            func = expression.func
            if (isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "models"
                    and func.attr in fields):
                return func.attr
            if isinstance(func, ast.Attribute):
                if (isinstance(func.value, ast.Attribute)
                        and func.value.attr == "_store"
                        and isinstance(func.value.value, ast.Name)
                        and func.value.value.id == "self"):
                    return None
                owner = _call_owner(func.value, info.get("cls"))
                annotation = owner_returns.get((owner, func.attr)) if owner else None
                if annotation is None:
                    annotation = returns.get(func.attr)
                return _first_model(annotation or "")
        return None

    # Retain the element model for local list/set/generator comprehensions so
    # ``set(matches)`` is checked just like ``set(book for book in books)``.
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, (ast.ListComp, ast.SetComp,
                                            ast.GeneratorExp))):
            continue
        model = expression_model(node.value.elt)
        if model:
            sequence_typed[node.targets[0].id] = model

    # A list filled with `.append(models.X(...))` carries X too: the live
    # search body built `results` that way and deduplicated it with
    # `dict.fromkeys(results)`, which hashes every model.
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append"
                and isinstance(node.func.value, ast.Name) and node.args):
            model = expression_model(node.args[0])
            if model:
                sequence_typed.setdefault(node.func.value.id, model)

    def comprehension_model(comprehension, member):
        """The model a comprehension member carries: a loop variable takes
        the element model of what it iterates."""
        if isinstance(member, ast.Name):
            for generator_ in comprehension.generators:
                if isinstance(generator_.target, ast.Name) \
                        and generator_.target.id == member.id:
                    return expression_model(generator_.iter)
        return expression_model(member)

    advice = ("; use a stable key such as the model ID and return the model "
              "objects")
    for node in ast.walk(tree):
        label = None
        if isinstance(node, ast.Call) and node.args:
            func = node.func
            if isinstance(func, ast.Name) and func.id in ("set", "frozenset"):
                label = f"{func.id}()"
            elif (isinstance(func, ast.Attribute) and func.attr == "fromkeys"
                    and isinstance(func.value, ast.Name)
                    and func.value.id in ("dict", "OrderedDict")):
                label = f"{func.value.id}.fromkeys()"
            if label:
                model = expression_model(node.args[0])
                if model:
                    found.append(
                        f"uses {label} to deduplicate mutable `{model}` "
                        f"models" + advice)
        elif isinstance(node, (ast.SetComp, ast.DictComp)):
            member = node.elt if isinstance(node, ast.SetComp) else node.key
            model = comprehension_model(node, member)
            if model:
                found.append(
                    (f"builds a set of mutable `{model}` models"
                     if isinstance(node, ast.SetComp)
                     else f"keys a dict by mutable `{model}` models")
                    + advice)
    declared_annotation = _return_annotation(info)
    declared_model = _declared_return(info)
    declared_collection = bool(re.search(
        r"\b(?:List|list|Set|set|Tuple|tuple|Iterable|Iterator|Sequence)\s*\[",
        declared_annotation))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        value = node.value
        if declared_collection and isinstance(value, ast.Name) \
                and value.id in typed:
            found.append(
                f"returns one `{typed[value.id]}` from a method declared "
                f"`-> {declared_annotation}`; the return annotation requires "
                "a collection")
        elif declared_collection and isinstance(value, ast.Call):
            func = value.func
            annotation = None
            if (isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "models"
                    and func.attr in fields):
                annotation = f"models.{func.attr}"
            elif isinstance(func, ast.Attribute):
                owner = _call_owner(func.value, info.get("cls"))
                annotation = owner_returns.get((owner, func.attr)) if owner else None
                if annotation is None:
                    annotation = returns.get(func.attr)
            if annotation and _direct_model(annotation):
                found.append(
                    f"returns one `{_direct_model(annotation)}` from a method "
                    f"declared `-> {declared_annotation}`; the return "
                    "annotation requires a collection")
        elif (not declared_collection and declared_model
              and isinstance(value, (ast.List, ast.Tuple, ast.Set,
                                     ast.ListComp, ast.SetComp,
                                     ast.GeneratorExp))):
            found.append(
                f"returns a collection from a method declared `-> "
                f"{declared_annotation}`; the return annotation requires "
                f"one `{declared_model}` or None")
        elif (not declared_collection and declared_model
              and isinstance(value, ast.Name)
              and value.id in sequence_typed):
            found.append(
                f"returns a collection of `{sequence_typed[value.id]}` from a "
                f"method declared `-> {declared_annotation}`; the return "
                f"annotation requires one `{declared_model}` or None")
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) \
                and isinstance(node.value, ast.Name):
            cls = typed.get(node.value.id)
            if cls and node.attr not in fields[cls] \
                    and (node.value.id, node.attr) not in seen:
                seen.add((node.value.id, node.attr))
                found.append(
                    f"`{node.value.id}.{node.attr}`: {cls} has no field "
                    f"`{node.attr}` (fields: {', '.join(fields[cls])})")
    found.extend(_date_assignment_complaints(tree))
    mutations = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign):
            targets = [node.target]
        else:
            continue
        for target in targets:
            if (isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in typed):
                mutations.setdefault(target.value.id, target.attr)
    updated = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and (node.func.attr == "update"
                     or node.func.attr.startswith("update_"))):
            continue
        for arg in list(node.args) + [kw.value for kw in node.keywords]:
            for inner in ast.walk(arg):
                if isinstance(inner, ast.Name) and inner.id in mutations:
                    updated.add(inner.id)
    for name in sorted(mutations):
        if name in read_names and name not in updated:
            found.append(
                f"`{name}.{mutations[name]}` is changed, but `{name}` is "
                "never passed to an update_* method; a dataclass is a copy, "
                "so the change is lost")
    if info.get("file") == "services.py" \
            and not (contract or {}).get("derives"):
        untyped_mutations = []
        for node in ast.walk(tree):
            targets = node.targets if isinstance(node, ast.Assign) \
                else [node.target] if isinstance(node, ast.AugAssign) else []
            for target in targets:
                if (isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id != "self"):
                    untyped_mutations.append(
                        f"{target.value.id}.{target.attr}")
        update_calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and (node.func.attr == "update"
                 or node.func.attr.startswith("update_"))]
        if untyped_mutations and not update_calls:
            found.append(
                f"changes `{untyped_mutations[0]}` in memory but never calls "
                "a repository update; a dataclass change is not saved")
    writes = [node for node in ast.walk(tree)
              if (isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Attribute)
                  and (node.func.attr == "create"
                       or node.func.attr.startswith("create_"))
                  and not _in_nested_function(node, parents))]
    raises = [node for node in ast.walk(tree)
              if isinstance(node, ast.Raise)
              and not _in_nested_function(node, parents)]
    for write in writes:
        chain = _block_chain(write, parents)
        if not chain:
            continue
        for raised in raises:
            if raised.lineno < write.lineno \
                    and _permits_post_write_raise(requirement, contract,
                                                  _raised_name(raised)) \
                    and not _raised_by_repository(files, _raised_name(raised)) \
                    and _block_chain(raised, parents)[:len(chain)] == chain:
                found.append(
                    f"the requirement says the check runs after the insert, "
                    f"but `raise {_raised_name(raised)}(...)` runs before "
                    f"`{write.func.attr}(...)`; create the record first, then "
                    "check — the stored record is the intended outcome")
                continue
            if raised.lineno <= write.lineno:
                continue
            if _block_chain(raised, parents)[:len(chain)] != chain:
                continue
            if _permits_post_write_raise(requirement, contract,
                                         _raised_name(raised)) \
                    or _raised_by_repository(files, _raised_name(raised)):
                continue
            found.append(
                f"`{write.func.attr}(...)` runs before `raise "
                f"{_raised_name(raised)}(...)`; the record is stored even "
                "when the operation is refused — validate first, create, "
                "then update; do not move the update ahead of the create")
    updates = [node for node in ast.walk(tree)
               if (isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute)
                   and node.func.attr.startswith("update_")
                   and not _in_nested_function(node, parents))]
    for update in updates:
        chain = _block_chain(update, parents)
        if not chain:
            continue
        for create in writes:
            if create.lineno <= update.lineno:
                continue
            if _block_chain(create, parents)[:len(chain)] != chain:
                continue
            found.append(
                f"`{update.func.attr}(...)` runs before "
                f"`{create.func.attr}(...)`; if the create fails, the "
                "change is kept without the new record — create first, "
                "then update")
    for name in sorted(loads):
        if name in params or name == "self" or name in module_names \
                or name in BODY_IMPORTS:
            continue
        if name in bound and loads[name] < bound[name]:
            found.append(f"reads `{name}` (line {loads[name]}) before it "
                         f"is assigned (line {bound[name]})")
    declared = _declared_return(info)
    if declared:
        annotation = _return_annotation(info)
        value_returns = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Return) and node.value is not None
            and not (isinstance(node.value, ast.Constant)
                     and node.value.value is None)]
        yields = [node for node in ast.walk(tree)
                  if isinstance(node, (ast.Yield, ast.YieldFrom))]
        if yields and not re.search(
                r"\b(?:Iterator|Generator|Iterable)\b", annotation):
            found.append(
                f"the body uses `yield`, but the method is declared "
                f"`-> {annotation}`; a generator function does not return "
                "that value")
        elif not value_returns:
            found.append(
                f"the method is declared `-> {annotation}`, but the body "
                "never returns a value")
        reported = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Return) \
                    or not isinstance(node.value, ast.Name):
                continue
            name = node.value.id
            for assign in ast.walk(tree):
                if not (isinstance(assign, ast.Assign)
                        and len(assign.targets) == 1
                        and isinstance(assign.targets[0], ast.Name)
                        and assign.targets[0].id == name
                        and isinstance(assign.value, ast.Call)):
                    continue
                func = assign.value.func
                method = func.attr if isinstance(func, ast.Attribute) else ""
                owner = (_call_owner(func.value, info.get("cls"))
                         if isinstance(func, ast.Attribute) else None)
                annotation = (owner_returns.get((owner, method))
                              if owner else None)
                if annotation is None:
                    annotation = returns.get(method, "")
                actual = _first_model(annotation)
                if actual and actual != declared:
                    key = (name, method, actual)
                    if key not in reported:
                        reported.add(key)
                        found.append(
                            f"returns `{name}` from `{method}(...)` "
                            f"(a {actual}) but the method is declared "
                            f"`-> models.{declared}`")
                    break
    found.extend(_contract_complaints(
        tree, contract, judge, "\n".join(body)))
    found += _keyword_call_complaints(tree, references_text)
    found += _positional_dict_complaints(tree, references_text)
    found += _scalar_return_complaints(tree, references_text)
    found += _repository_call_complaints(tree, references_text)
    found += _entity_create_usage_complaints(tree, references_text)
    found += _store_operator_complaints(tree)
    return found


def _last_name(value):
    """The final segment of a contract reference (`Repo.update_x` -> `update_x`)."""
    return str(value).rsplit(".", 1)[-1]


def _target_names_of(target):
    """Field names a store target writes: an attribute or a string subscript."""
    if isinstance(target, (ast.Tuple, ast.List)):
        names = set()
        for item in target.elts:
            names |= _target_names_of(item)
        return names
    if isinstance(target, ast.Attribute):
        return {target.attr}
    if isinstance(target, ast.Subscript) \
            and isinstance(target.slice, ast.Constant) \
            and isinstance(target.slice.value, str):
        return {target.slice.value}
    return set()


def _assignment(node):
    """`(targets, value)` for an assignment, ann-assignment or aug-assignment."""
    if isinstance(node, ast.Assign):
        return node.targets, node.value
    if isinstance(node, ast.AugAssign):
        return [node.target], node.value
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return [node.target], node.value
    return [], None


def _date_assignment_complaints(tree):
    """Reject an integer expression stored as a date.

    `due_date=book.published_year + 10` compiles and then fails at the first
    `.isoformat()`; a date field accepts a date, a datetime, an ISO string or
    `None`, and arithmetic only makes sense with `datetime.timedelta`.
    """
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            name = keyword.arg or ""
            if not (name.endswith(("_date", "_time"))
                    or name in ("date", "time")):
                continue
            value = keyword.value
            if isinstance(value, ast.Constant) and value.value is None:
                continue
            bad = (isinstance(value, ast.Constant)
                   and isinstance(value.value, (int, float)))
            if isinstance(value, ast.BinOp):
                timedelta = any(
                    isinstance(inner, ast.Attribute)
                    and inner.attr == "timedelta"
                    for inner in ast.walk(value))
                bad = bad or not timedelta
            if bad:
                found.append(
                    f"sets `{name}` from an arithmetic expression that is not "
                    "a date; use a date/datetime or `datetime.timedelta`")
    return found


def _mapping_items(node, tree):
    """`(key, value)` pairs of a dict literal or a local dict variable."""
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                yield key.value, value
        return
    if isinstance(node, ast.Name):
        for text in _assigned_values(tree, node.id):
            try:
                value = ast.parse(text, mode="eval").body
            except SyntaxError:
                continue
            yield from _mapping_items(value, tree)


def _field_writes(tree, field):
    """Every write of `field`, with the expression assigned or passed.

    A service saves through the repository API, so `update(return_date=...)`
    is a write exactly as `loan.return_date = ...` is; both shapes carry the
    value the contract checks need to see. A repository path may also build a
    patch mapping (`patch = {'stock': value}`) and pass it to
    `store.update(..., patch)`; the mapping key is the write.
    """
    writes = []
    for node in ast.walk(tree):
        targets, value = _assignment(node)
        if any(field in _target_names_of(target) for target in targets):
            writes.append((node, value))
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == field:
                    writes.append((node, keyword.value))
            for argument in node.args:
                for key, mapped in _mapping_items(argument, tree):
                    if key == field:
                        writes.append((node, mapped))
    return writes


def _mentions_field(node, field):
    """True when an expression reads `field` as an attribute or string key.

    Store records are dicts, so `record.get("stock_quantity")` is the
    documented read shape just as `record.stock_quantity` is for a model.
    Only the `.get`/`setdefault`/`pop` key counts; a bare string constant
    elsewhere (a log message) is not a field read.
    """
    if node is None:
        return False
    for inner in ast.walk(node):
        if field in _target_names_of(inner):
            return True
        if (isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Attribute)
                and inner.func.attr in ("get", "setdefault", "pop")
                and inner.args
                and isinstance(inner.args[0], ast.Constant)
                and inner.args[0].value == field):
            return True
    return False


def _mentions_field_resolved(tree, node, field, seen=None):
    """Like `_mentions_field`, following simple local assignments.

    A correct body often writes `current = wine.stock_quantity`, computes
    `new = current + quantity`, then assigns `wine.stock_quantity = new`.
    The contract is about the field, not the spelling of the local variable,
    so follow a Name back to its assigned expression before judging the
    increment.
    """
    if node is None:
        return False
    if _mentions_field(node, field):
        return True
    seen = set() if seen is None else seen
    if isinstance(node, ast.Name):
        if node.id in seen:
            return False
        seen = set(seen)
        seen.add(node.id)
        for value in _assigned_values(tree, node.id):
            try:
                inner = ast.parse(value, mode="eval").body
            except SyntaxError:
                continue
            if _mentions_field_resolved(tree, inner, field, seen):
                return True
    if isinstance(node, ast.BinOp):
        return (_mentions_field_resolved(tree, node.left, field, seen)
                or _mentions_field_resolved(tree, node.right, field, seen))
    return False


def _resolved_binops(tree, node, seen=None):
    """BinOps assigned to `node`, following simple local names."""
    if isinstance(node, ast.BinOp):
        return [node]
    if not isinstance(node, ast.Name):
        return []
    seen = set() if seen is None else seen
    if node.id in seen:
        return []
    seen = set(seen)
    seen.add(node.id)
    found = []
    for value in _assigned_values(tree, node.id):
        try:
            inner = ast.parse(value, mode="eval").body
        except SyntaxError:
            continue
        found.extend(_resolved_binops(tree, inner, seen))
    return found


def _contract_literal(value):
    """`(expected, checkable)` for a contract effect value.

    Contract values may be quoted Python literals (`'confirmed'`), bare
    string literals (`returned`) or parameter names (`new_role`). The proof
    still has to find one of those forms on the assigned RHS, never merely a
    matching word elsewhere in the body.
    """
    if value is None:
        return None, False
    if not isinstance(value, str):
        return value, True
    text = value.strip()
    if not text:
        return None, False
    try:
        return ast.literal_eval(text), True
    except (ValueError, SyntaxError):
        return text, True


def _target_expression(node, target):
    """Render `node` with the target object prefix removed.

    A contract value can name the field alone (`not is_active`) while the body
    names it through the target object (`not member.is_active`). Both prove
    the same assignment; an access through a different object does not.
    """
    owner = field = ""
    if isinstance(target, str) and "." in target:
        owner, field = target.rsplit(".", 1)
    try:
        expression = ast.parse(ast.unparse(node), mode="eval").body
    except (SyntaxError, ValueError):
        return None
    if owner:
        class Strip(ast.NodeTransformer):
            def visit_Attribute(self, attribute):
                self.generic_visit(attribute)
                if ast.unparse(attribute) == target:
                    return ast.copy_location(
                        ast.Name(id=field, ctx=ast.Load()), attribute)
                return attribute
        expression = Strip().visit(expression)
        ast.fix_missing_locations(expression)
    return ast.dump(expression, include_attributes=False)


def _rhs_has_literal(node, expected, target=""):
    """True when an assigned RHS is literally `expected` or names it."""
    if isinstance(expected, str):
        if isinstance(node, ast.Name) and node.id == expected:
            return True
        actual = _target_expression(node, target)
        wanted = _target_expression(ast.parse(expected, mode="eval"), target) \
            if _is_expression(expected) else None
        if actual is not None and actual == wanted:
            return True
    try:
        return ast.literal_eval(node) == expected
    except (ValueError, SyntaxError):
        return False


def _is_expression(text):
    try:
        ast.parse(text, mode="eval")
        return True
    except (SyntaxError, ValueError):
        return False


def _read_call_matches(call, read):
    """True when a call reads the entity/repository named by a contract read."""
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
        return False
    method = normalize(call.func.attr)
    if method.startswith(("create", "update", "delete", "remove")):
        return False
    entity = str(read.get("entity") or "")
    repository = str(read.get("repository") or "")
    owner = call.func.value
    repo_name = _repo_name(owner)
    if repository and repo_name == repository:
        return True
    if isinstance(owner, ast.Attribute) and owner.attr == "_store":
        if not call.args or not isinstance(call.args[0], ast.Constant):
            return False
        return call.args[0].value == entity
    return False


def _read_usage(tree, read):
    """`(read_found, field_found)` from the actual read-to-field dataflow.

    A contract read is proven only when a repository/store read is assigned
    (or iterated), and the demanded field is accessed on that alias. A string
    constant such as `"name"` in a log is not a read.
    """
    aliases = set()
    read_found = False
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
            elif isinstance(node, (ast.For, ast.comprehension)):
                targets = [node.target]
                value = node.iter
            else:
                continue
            if value is None:
                continue
            matches = _read_call_matches(value, read) \
                or (isinstance(value, ast.Name) and value.id in aliases)
            if matches:
                read_found = read_found or _read_call_matches(value, read)
                for target in targets:
                    if isinstance(target, ast.Name) and target.id not in aliases:
                        aliases.add(target.id)
                        changed = True
    read_found = read_found or any(
        _read_call_matches(node, read) for node in ast.walk(tree))
    field = str(read.get("field") or "")

    def direct_read(node):
        return _read_call_matches(node, read)

    def call_uses_field(call):
        for keyword in call.keywords:
            if keyword.arg == field:
                return True
        for argument in call.args:
            for inner in ast.walk(argument):
                if isinstance(inner, ast.Constant) and inner.value == field:
                    return True
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and direct_read(node) \
                and call_uses_field(node):
            return True, True
        if isinstance(node, ast.Attribute) and node.attr == field:
            if isinstance(node.value, ast.Name) and node.value.id in aliases:
                return read_found, True
            if direct_read(node.value):
                return True, True
        if isinstance(node, ast.Subscript):
            key = node.slice
            if isinstance(key, ast.Constant) and key.value == field:
                if isinstance(node.value, ast.Name) and node.value.id in aliases:
                    return read_found, True
                if direct_read(node.value):
                    return True, True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "getattr" and len(node.args) >= 2:
            target, name = node.args[0], node.args[1]
            if isinstance(name, ast.Constant) and name.value == field \
                    and isinstance(target, ast.Name) and target.id in aliases:
                return read_found, True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "get" and isinstance(node.func.value, ast.Name) \
                and node.func.value.id in aliases and node.args \
                and isinstance(node.args[0], ast.Constant) \
                and node.args[0].value == field:
            return read_found, True
    return read_found, False


def _call_names(tree):
    """Method names called anywhere in the body (`update_book`, `now`, ...)."""
    return {node.func.attr for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)}


def _signature_parameters(references_text):
    """`{(class, method): [parameter, ...]}` from repository source OR lines.

    `fill_stubs` passes the repositories module for its return types, while
    the prompt and tests may pass the shorter `Class.method(...)` lines.
    Accept both shapes so a keyword check uses the same signatures the body
    was shown.
    """
    mapping = {}
    cls = None
    for line in (references_text or "").splitlines():
        stripped = line.strip()
        match = re.match(r"^class (\w+)", stripped)
        if match:
            cls = match.group(1)
            continue
        dotted = re.match(r"^(\w+)\.(\w+)\((.*)\)(?:\s*->.*)?$",
                          stripped)
        method = re.match(r"^def (\w+)\((.*)\)(?:\s*->.*)?:$", stripped)
        if dotted:
            owner, name, params_text = (
                dotted.group(1), dotted.group(2), dotted.group(3))
        elif method and cls:
            owner, name, params_text = (
                cls, method.group(1), method.group(2))
        else:
            continue
        if "**" in params_text:
            mapping[(owner, name)] = None
            continue
        try:
            node = ast.parse("def _f(" + params_text + "):\n    pass\n").body[0]
        except SyntaxError:
            continue
        params = [arg.arg for arg in (*node.args.posonlyargs,
                                      *node.args.args,
                                      *node.args.kwonlyargs)
                  if arg.arg not in ("self", "cls")]
        if node.args.vararg:
            params.append(node.args.vararg.arg)
        if node.args.kwarg:
            params.append(node.args.kwarg.arg)
        mapping[(owner, name)] = params
    return mapping


def _repo_name(node):
    """The repository name in `self._repos['BookRepository']`, or None."""
    if not isinstance(node, ast.Subscript):
        return None
    owner = node.value
    if not (isinstance(owner, ast.Attribute)
            and owner.attr == "_repos"
            and isinstance(owner.value, ast.Name)
            and owner.value.id == "self"):
        return None
    key = node.slice
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return None


# Spellings a body reaches for when it means a supported operator.
_OPERATOR_SYNONYMS = {"is": "eq", "==": "eq", "=": "eq", "equals": "eq",
                      "<": "lt", ">": "gt", "<=": "le", ">=": "ge"}


def _store_operator_complaints(tree):
    """Reject a `select` operator the store does not implement.

    Criteria reach `select` as a literal list or through a name the body
    fills first (`criteria.append(('return_date', 'is', None))`); both are
    read, because a live body used the unsupported `is` that way and the
    store raised `unknown operator` at run time.
    """
    supported = set(STORE_CONTRACT.criteria_operators)
    allowed = ", ".join(f"`{name}`" for name in
                        STORE_CONTRACT.criteria_operators)
    items, names = [], set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "select"):
            continue
        owner = node.func.value
        if not (isinstance(owner, ast.Attribute) and owner.attr == "_store"
                and isinstance(owner.value, ast.Name)
                and owner.value.id == "self"):
            continue
        if len(node.args) < 2:
            continue
        criteria = node.args[1]
        if isinstance(criteria, (ast.List, ast.Tuple)):
            items.extend(criteria.elts)
        elif isinstance(criteria, ast.Name):
            names.add(criteria.id)
    if names:
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) \
                    and node.targets[0].id in names \
                    and isinstance(node.value, (ast.List, ast.Tuple)):
                items.extend(node.value.elts)
            elif isinstance(node, ast.AugAssign) \
                    and isinstance(node.target, ast.Name) \
                    and node.target.id in names \
                    and isinstance(node.value, (ast.List, ast.Tuple)):
                items.extend(node.value.elts)
            elif isinstance(node, ast.Call) \
                    and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id in names and node.args:
                if node.func.attr in ("append", "insert"):
                    items.append(node.args[-1])
                elif node.func.attr == "extend" \
                        and isinstance(node.args[0], (ast.List, ast.Tuple)):
                    items.extend(node.args[0].elts)
    found = []
    for item in items:
        if not (isinstance(item, (ast.Tuple, ast.List))
                and len(item.elts) >= 2):
            continue
        operator = item.elts[1]
        if isinstance(operator, ast.Constant) \
                and isinstance(operator.value, str) \
                and operator.value not in supported:
            message = (f"calls `self._store.select` with operator "
                       f"`{operator.value}`; the store supports only "
                       f"{allowed}")
            if operator.value in _OPERATOR_SYNONYMS:
                message += (f"; write `{_OPERATOR_SYNONYMS[operator.value]}` "
                            "(a null test is `eq` with `None`)"
                            if _OPERATOR_SYNONYMS[operator.value] == "eq"
                            else f"; write "
                                 f"`{_OPERATOR_SYNONYMS[operator.value]}`")
            if message not in found:
                found.append(message)
    return found


def _keyword_parameter(name, params, used):
    """The declared parameter a wrong keyword most likely means.

    A live service body wrote `read_one_book(book_id=loan.book_id)` and
    `update_book(book_id=loan.book_id, book=book)` for signatures
    `(book_id_or_isbn, book)`. The complaint can then quote the exact
    positional call instead of only naming the mismatch, which is what
    the small model followed on the single-parameter method.
    """
    for param in params:
        if param == name and param not in used:
            return param
    prefixed = [param for param in params
                if param not in used and param.startswith(name + "_")]
    if len(prefixed) == 1:
        return prefixed[0]
    extended = [param for param in params
                if param not in used and name.startswith(param + "_")]
    if len(extended) == 1:
        return extended[0]
    name_tokens = set(name.split("_"))
    shared = [param for param in params
              if param not in used
              and name_tokens & set(param.split("_"))]
    return shared[0] if len(shared) == 1 else None


def _positional_call(node, params):
    """The same repository call with every keyword passed positionally.

    `node` must have keywords only (no positional arguments) and every
    keyword must map to one declared parameter. A call that already uses a
    declared keyword is left alone; the caller decides whether it needs a
    rewrite.
    """
    used = set()
    values = {}
    for keyword in node.keywords:
        if keyword.arg is None:
            return None
        matched = _keyword_parameter(keyword.arg, params, used)
        if matched is None:
            return None
        used.add(matched)
        values[matched] = ast.unparse(keyword.value)
    ordered = [values[param] for param in params if param in values]
    return (f"{ast.unparse(node.func)}(" + ", ".join(ordered) + ")")


def _qualify_error_names(body, error_names):
    """Write a known error class as `errors.Name` when the model left it bare.

    The generated service modules import `errors`; a body that raises
    `MemberNotFoundError` instead of `errors.MemberNotFoundError` compiles but
    fails the module-name check, and a small model repeats it on repair asks.
    Qualifying the class is mechanical: only names declared in `errors.py`
    are touched, and an already qualified `errors.Name` is left alone.
    """
    if not body or not error_names:
        return list(body)
    pattern = re.compile(
        r"(?<![\w.])(" + "|".join(re.escape(name)
                                  for name in sorted(error_names, key=len,
                                                     reverse=True))
        + r")\b")
    return [pattern.sub(r"errors.\1", line) for line in body]


def _normalise_repository_returns(body, info, filename):
    """Honour a repository's declared list return with model objects.

    A live library search body appended raw store dictionaries and then
    called `dict.fromkeys(results)`, which raises `TypeError: unhashable
    type: 'dict'` before the method can return. Another filter returned the
    store's dictionaries directly for its no-argument branch. The declared
    return is `list[models.X]`, so the mechanical repair wraps every return
    in `_model_list`, which converts dictionaries and deduplicates by id.
    Only repository list returns are touched; service bodies keep their own
    contract and are not second-guessed here.
    """
    if filename != "repositories.py" or not body:
        return list(body)
    annotation = _return_annotation(info)
    model_name = _declared_return(info)
    if not model_name or not re.search(
            r"\b(?:list|List|Sequence|Iterable|Set|set|Tuple|tuple)\s*\[",
            annotation):
        return list(body)
    source = textwrap.dedent("\n".join(body))
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return list(body)

    class Rewrite(ast.NodeTransformer):
        def visit_Call(self, node):
            node = self.generic_visit(node)
            func = node.func
            if (isinstance(func, ast.Attribute)
                    and func.attr == "fromkeys"
                    and isinstance(func.value, ast.Name)
                    and func.value.id in ("dict", "OrderedDict")
                    and node.args):
                # The result is normalized and deduplicated by `_model_list`;
                # evaluating `dict.fromkeys` first is what raises on a dict.
                return node.args[0]
            return node

        def visit_Return(self, node):
            node = self.generic_visit(node)
            value = node.value
            if value is None or (isinstance(value, ast.Constant)
                                 and value.value is None):
                return node
            if (isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Name)
                    and value.func.id == "_model_list"):
                return node
            replacement = ast.Call(
                func=ast.Name(id="_model_list", ctx=ast.Load()),
                args=[value, ast.Attribute(
                    value=ast.Name(id="models", ctx=ast.Load()),
                    attr=model_name, ctx=ast.Load())],
                keywords=[])
            return ast.Return(value=replacement)

    try:
        rewritten = ast.fix_missing_locations(Rewrite().visit(tree))
        text = ast.unparse(rewritten)
        compile("def _body():\n" + textwrap.indent(text, "    "),
                "repositories.py", "exec")
    except (SyntaxError, ValueError):
        return list(body)
    return text.splitlines()


def _normalise_store_calls(body):
    """Supply the missing record key in a three-argument `Store.update`.

    `Store.update(entity, pk_name, key, values, error=None)` needs both the
    key and the changed values.  A live body wrote
    `self._store.update("Book", self.PK, book)` after mutating the record
    dict; the third argument is the values, and the key is that record's own
    primary-key value.  Only a name assigned from a store read/write is
    rewritten, because that value is a record dict the store can key.
    """
    if not body:
        return list(body)
    source = textwrap.dedent("\n".join(body))
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return list(body)
    records = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)):
            continue
        func = node.value.func
        if (isinstance(func, ast.Attribute)
                and func.attr in ("get", "add")
                and isinstance(func.value, ast.Attribute)
                and isinstance(func.value.value, ast.Name)
                and func.value.value.id == "self"
                and func.value.attr == "_store"):
            records.add(node.targets[0].id)

    class Rewrite(ast.NodeTransformer):
        changed = False

        def visit_Call(self, node):
            node = self.generic_visit(node)
            func = node.func
            if not (isinstance(func, ast.Attribute)
                    and func.attr == "update"
                    and isinstance(func.value, ast.Attribute)
                    and isinstance(func.value.value, ast.Name)
                    and func.value.value.id == "self"
                    and func.value.attr == "_store"
                    and len(node.args) == 3
                    and not node.keywords):
                return node
            values = node.args[2]
            if not (isinstance(values, ast.Name) and values.id in records):
                return node
            node.args = [node.args[0], node.args[1],
                         ast.Subscript(value=values,
                                       slice=node.args[1],
                                       ctx=ast.Load()),
                         values]
            self.changed = True
            return node

    rewrite = Rewrite()
    try:
        rewritten = ast.fix_missing_locations(rewrite.visit(tree))
        if not rewrite.changed:
            return list(body)
        text = ast.unparse(rewritten)
        compile("def _body():\n" + textwrap.indent(text, "    "),
                "repositories.py", "exec")
    except (SyntaxError, ValueError):
        return list(body)
    return text.splitlines()


def _normalise_create_return_usage(body, references_text):
    """Use the created record's key when a body treats the record as an id.

    `order_id = OrderRepository.create(...)` returns the `Order` dataclass in
    the generated repository, not an integer. A later
    `read_one(id=order_id)` or `OrderItemRepository.create(order_id=order_id)`
    therefore needs `order_id.id`. The rewrite is syntax-driven and only
    applies to variables assigned directly from a repository `create`.
    """
    if not body:
        return list(body)
    returns = {}
    for line in _method_signatures(references_text):
        match = re.match(r"^(\w+)\.(\w+)\(.*\)\s*->\s*(.+?)\s*$", line)
        if match:
            returns[(match.group(1), match.group(2))] = match.group(3).strip()
    if not returns:
        return list(body)
    wrapped = "def _body(self):\n" + "\n".join(
        ("    " + line) if line.strip() else "" for line in body)
    try:
        tree = ast.parse(wrapped)
    except SyntaxError:
        return list(body)
    created = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)):
            continue
        func = node.value.func
        if not isinstance(func, ast.Attribute):
            continue
        repo = _repo_name(func.value)
        if repo is None:
            continue
        declared = returns.get((repo, func.attr))
        if not declared or declared.lower() in ("none", "nontype", "int", "str",
                                                "bool", "float", "uuid"):
            continue
        created[node.targets[0].id] = True
    if not created:
        return list(body)

    class Rewrite(ast.NodeTransformer):
        def visit_Call(self, node):
            node = self.generic_visit(node)
            if not (isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("read_one", "update", "delete",
                                            "create")):
                return node
            for keyword in node.keywords:
                if (keyword.arg == "id" or (keyword.arg or "").endswith("_id")) \
                        and isinstance(keyword.value, ast.Name) \
                        and keyword.value.id in created:
                    keyword.value = ast.Attribute(
                        value=keyword.value, attr="id", ctx=ast.Load())
            if node.func.attr in ("read_one", "update", "delete"):
                for index, arg in enumerate(node.args):
                    if isinstance(arg, ast.Name) and arg.id in created:
                        node.args[index] = ast.Attribute(
                            value=arg, attr="id", ctx=ast.Load())
            return node

    try:
        rewritten = ast.fix_missing_locations(Rewrite().visit(tree))
        text = ast.unparse(rewritten)
        lines = text.splitlines()[1:]
        return [line[4:] if line.startswith("    ") else line for line in lines]
    except (SyntaxError, ValueError):
        return list(body)


def _add_collection_creates(body, contract, method, files):
    """Complete a service body that creates a parent but omits its collection.

    The contract names the related create; the method signature names the
    collection; the parent create assignment in the body supplies the key.
    The inserted loop is generic: it forwards each item's own fields and
    overrides only the parent foreign key.
    """
    if not body or not isinstance(contract, dict):
        return list(body)
    creates = contract.get("creates") or []
    if len(creates) < 2:
        return list(body)
    param_names = ([p.get("name") for p in method.get("params") or []
                    if isinstance(p, dict)] if isinstance(method, dict)
                   else [])
    if not param_names:
        param_names = _stub_params(method if isinstance(method, dict) else {})
    target = collection = None
    for candidate in creates:
        if not (isinstance(candidate, dict) and candidate.get("call")
                and candidate.get("class")):
            continue
        candidate_name = candidate["class"]
        candidate_collection = next(
            (name for name in param_names
             if isinstance(name, str) and name.endswith("s")
             and normalize(name)[:-1] == normalize(candidate_name)),
            None)
        if candidate_collection:
            target, collection = candidate, candidate_collection
            break
    if target is None or collection is None:
        return list(body)
    target_class = target["class"]
    call_parts = target["call"].split(".")
    if len(call_parts) < 2:
        return list(body)
    target_repo, target_method = call_parts[-2], call_parts[-1]
    source = textwrap.dedent("\n".join(body))
    try:
        function = ast.parse("def _body(self):\n" + textwrap.indent(source, "    ")).body[0]
    except SyntaxError:
        return list(body)
    parent = None
    for statement in function.body:
        if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and isinstance(statement.value, ast.Call)
                and isinstance(statement.value.func, ast.Attribute)
                and statement.value.func.attr == "create"):
            continue
        parent = (statement.targets[0].id, ast.unparse(statement.value.func.value))
        break
    if parent is None:
        return list(body)
    parent_var, parent_receiver = parent
    parent_entity = ""
    match = re.search(r"['\"](\w+)Repository['\"]", parent_receiver)
    if match:
        parent_entity = match.group(1)
    fk = f"{parent_entity.lower()}_id" if parent_entity else "id"
    # Only forward keys that the related model declares; the generated create
    # would reject an unknown keyword.
    model_text = files.get("models.py") or ""
    fields = []
    for line in model_text.splitlines():
        if line.startswith(f"class {target_class}"):
            fields = []
        elif line.startswith("class "):
            fields = None
        elif fields is not None:
            match = re.match(r"    (\w+):", line)
            if match:
                fields.append(match.group(1))
    for name in list(fields or []):
        if name == fk:
            fields.remove(name)
    loop_text = (
        f"for item in {collection} or []:\n"
        f"    payload = dict(item)\n"
        f"    payload[{fk!r}] = {parent_var}.id\n"
        f"    self._repos[{target_repo!r}].{target_method}(**payload)")
    loop = ast.parse(loop_text).body
    new_body = []
    inserted = False
    for statement in function.body:
        new_body.append(statement)
        if (not inserted and isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and statement.targets[0].id == parent_var):
            new_body.extend(loop)
            inserted = True
    if not inserted:
        return list(body)
    function.body = new_body
    try:
        text = ast.unparse(function)
        lines = text.splitlines()[1:]
        return [line[4:] if line.startswith("    ") else line for line in lines]
    except (SyntaxError, ValueError):
        return list(body)


def _normalise_repository_keywords(body, references_text):
    """Pass a repository call's values positionally when its keywords are
    unambiguous aliases of the declared parameters.

    A live `borrow_book` answer wrote `read_one_book(book_id=book_id)` for
    a signature `(book_id_or_isbn)` and repeated it on every repair ask,
    even with the exact positional call quoted back: the local parameter
    and the model field are both `book_id`, so the keyword looks right to
    the model. The mapping is mechanical and unique, and passing the value
    positionally is always safe. A call whose keywords map ambiguously is
    left for `_keyword_call_complaints` to refuse.

    Returns the possibly rewritten body and the `Class.method` labels whose
    call was rewritten, so the run can say what it changed.
    """
    signatures = _signature_parameters(references_text)
    if not signatures or not body:
        return list(body), []
    wrapped = "def _body():\n" + "\n".join(
        ("    " + line) if line.strip() else "" for line in body)
    try:
        tree = ast.parse(wrapped)
    except SyntaxError:
        return list(body), []
    edits, labels = [], []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = node.func
        if not isinstance(method, ast.Attribute):
            continue
        repo = _repo_name(method.value)
        if repo is None:
            continue
        params = signatures.get((repo, method.attr))
        if params is None or not node.keywords or node.args:
            continue
        if all(keyword.arg in params for keyword in node.keywords):
            continue
        replacement = _positional_call(node, params)
        if replacement is None:
            continue
        if node.lineno != node.end_lineno:
            # A multi-line call may contain comments; rewriting it would
            # discard them. Leave it to the complaint instead.
            continue
        edits.append((node, replacement))
        labels.append(f"{repo}.{method.attr}")
    rewritten = list(body)
    for node, replacement in sorted(
            edits, key=lambda item: (item[0].lineno, item[0].col_offset),
            reverse=True):
        index = node.lineno - 2
        if not 0 <= index < len(rewritten):
            continue
        line = rewritten[index]
        start, end = node.col_offset - 4, node.end_col_offset - 4
        if start < 0 or end > len(line):
            continue
        rewritten[index] = line[:start] + replacement + line[end:]
    return rewritten, labels


def _entity_create_usage_complaints(tree, references_text):
    """Reject an entity returned by `create` used as a scalar id.

    Repositories return the created model; a body that assigns
    `order_id = OrderRepository.create(...)` then calls
    `read_one(id=order_id)` has mistaken the record for its key. The signatures
    come from the generated repositories module, so this is independent of the
    domain and of the method name.
    """
    returns = {}
    for line in _method_signatures(references_text):
        match = re.match(r"^(\w+)\.(\w+)\(.*\)\s*->\s*(.+?)\s*$", line)
        if match:
            returns[(match.group(1), match.group(2))] = match.group(3).strip()
    if not returns:
        return []
    scalar = re.compile(
        r"^(?:int|bool|float|str|None|NoneType|UUID|Any|dict|list\[)"
        r"(?:\s*\|.*)?$", re.IGNORECASE)
    created = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)):
            continue
        func = node.value.func
        if not isinstance(func, ast.Attribute):
            continue
        repo = _repo_name(func.value)
        if repo is None:
            continue
        declared = returns.get((repo, func.attr))
        if not declared or scalar.match(declared):
            continue
        created[node.targets[0].id] = f"{repo}.{func.attr}"
    found = []
    for name, call in created.items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "id" or (keyword.arg or "").endswith("_id"):
                    if isinstance(keyword.value, ast.Name) and keyword.value.id == name:
                        found.append(
                            f"`{name}` is assigned from `{call}`, which returns "
                            "an entity, but is passed as an id; read the created "
                            f"record's key (`{name}.id` or its declared primary key)")
                        break
            if found and found[-1].startswith(f"`{name}`"):
                break
        # A positional id into a repository read/update/delete is the same
        # mistake without a keyword to inspect.
        if any(item.startswith(f"`{name}`") for item in found):
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("read_one", "update", "delete")):
                continue
            if any(isinstance(arg, ast.Name) and arg.id == name
                   for arg in node.args):
                found.append(
                    f"`{name}` is assigned from `{call}`, which returns an "
                    f"entity, but is passed as an id to `{node.func.attr}`; "
                    f"use `{name}.id` or its declared primary key")
                break
    return found


def _keyword_call_complaints(tree, references_text):
    """Reject a repository keyword the repository signature does not define."""
    signatures = _signature_parameters(references_text)
    if not signatures:
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = node.func
        if not isinstance(method, ast.Attribute):
            continue
        repo = _repo_name(method.value)
        if repo is None:
            continue
        params = signatures.get((repo, method.attr))
        if params is None:
            continue
        for keyword in node.keywords:
            if keyword.arg is None or keyword.arg in params:
                continue
            declared = ("none: it takes no parameters" if not params
                        else f"`{params[0]}`" if len(params) == 1
                        else "one of " + ", ".join(
                            f"`{name}`" for name in params))
            suggestion = ""
            if not node.args:
                used = set()
                ordered = []
                for item in node.keywords:
                    matched = (None if item.arg is None
                               else _keyword_parameter(item.arg, params, used))
                    if matched is None:
                        ordered = None
                        break
                    used.add(matched)
                    ordered.append(ast.unparse(item.value))
                if ordered:
                    suggestion = (
                        f"; write `{ast.unparse(node.func)}("
                        + ", ".join(ordered) + ")`")
            found.append(
                f"passes keyword `{keyword.arg}` to `{repo}.{method.attr}`, "
                f"whose declared parameter is {declared}; pass the value "
                f"positionally or use the declared keyword{suggestion}")
            break
    return found


def _positional_dict_complaints(tree, references_text):
    """Reject a field dict passed into a scalar repository parameter.

    A method that declares scalar parameters does not take a field dict;
    only a method that declares a mapping (`update(id, data)`) does.
    """
    signatures = _signature_parameters(references_text)
    if not signatures:
        return []
    mapping_names = {"data", "updates", "values", "patch", "fields"}
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = node.func
        if not isinstance(method, ast.Attribute):
            continue
        repo = _repo_name(method.value)
        if repo is None:
            continue
        params = signatures.get((repo, method.attr))
        if params is None:
            continue
        for index, argument in enumerate(node.args):
            if not isinstance(argument, ast.Dict):
                continue
            if index < len(params) and params[index] in mapping_names:
                continue
            target = params[index] if index < len(params) else "an extra parameter"
            found.append(
                f"passes a dict positionally to `{repo}.{method.attr}(...)`, "
                f"where parameter {index + 1} is `{target}`; pass the field "
                "as a keyword instead")
            break
    return found


def _scalar_return_complaints(tree, references_text):
    """Reject a scalar repository result treated as a record.

    A repository `create(...) -> int` returns the new id. A body that
    assigns it to a record variable and reads its fields crashes; the
    record must be read back first.
    """
    returns = {}
    for line in _method_signatures(references_text):
        match = re.match(
            r"^(\w+)\.(\w+)\(.*\)\s*->\s*(.+?)\s*$", line)
        if match:
            returns[(match.group(1), match.group(2))] = match.group(3)
    if not returns:
        return []
    scalar = re.compile(
        r"^(?:int|bool|float|str|None|NoneType)"
        r"(?:\s*\|\s*(?:None|NoneType))?$")
    assigned = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        value = node.value
        if not (isinstance(target, ast.Name) and isinstance(value, ast.Call)):
            continue
        func = value.func
        if not isinstance(func, ast.Attribute):
            continue
        repo = _repo_name(func.value)
        if repo is None:
            continue
        declared = returns.get((repo, func.attr))
        if declared and scalar.match(declared):
            assigned[target.id] = f"{repo}.{func.attr}"
    found = []
    for name, call in assigned.items():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == name):
                found.append(
                    f"assigns `{name} = {call}(...)`, which returns "
                    "a scalar (the new id), then reads "
                    f"`{name}.{node.attr}` as if it were a record; read it "
                    "back with `read_one` first")
                break
    return found


def _repository_call_complaints(tree, references_text):
    """Reject a method called on a repository that does not define it.

    A service body guessed a repository finder that did not exist
    while the method is declared on `CategoryRepository`; the call reads
    fine and fails only when reached. The module's own repository
    signatures are the only authority.
    """
    signatures = _signature_parameters(references_text)
    if not signatures:
        return []
    owners = {}
    for repo, method in signatures:
        owners.setdefault(method, set()).add(repo)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = node.func
        if not isinstance(method, ast.Attribute):
            continue
        repo = _repo_name(method.value)
        if repo is None or (repo, method.attr) in signatures:
            continue
        elsewhere = sorted(owners.get(method.attr, set()) - {repo})
        if elsewhere:
            found.append(
                f"calls `{repo}.{method.attr}(...)`, but {repo} does not "
                f"define `{method.attr}`; it is declared on "
                + " or ".join(f"`{name}`" for name in elsewhere))
        else:
            found.append(
                f"calls `{repo}.{method.attr}(...)`, but no repository "
                "declares that method")
    return found


def _raise_names(tree):
    """Exception names raised anywhere in the body."""
    return {_raised_name(node) for node in ast.walk(tree)
            if isinstance(node, ast.Raise)}


def _expression(text):
    """A contract's condition as an AST expression, or None when it is prose."""
    try:
        return ast.parse(str(text), mode="eval").body
    except (SyntaxError, ValueError):
        return None


def _same_expression(left, right):
    """True when two parsed conditions are structurally identical."""
    return (left is not None and right is not None
            and ast.dump(left, include_attributes=False)
            == ast.dump(right, include_attributes=False))


def _alias_expression(node):
    """Render an expression with attribute roots replaced by one alias.

    `event.status == 'pending'` and `registration.status == 'pending'` are
    the same guard over two local names. Only the root of an attribute chain
    is erased; field paths, operators and literals still have to match.
    """
    if node is None:
        return None

    class Alias(ast.NodeTransformer):
        def visit_Attribute(self, attribute):
            self.generic_visit(attribute)
            root = attribute
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name):
                replacement = ast.Name(id="_alias", ctx=ast.Load())
                base = replacement
                chain = []
                current = attribute
                while isinstance(current, ast.Attribute):
                    chain.append(current.attr)
                    current = current.value
                for attr in reversed(chain):
                    base = ast.Attribute(value=base, attr=attr,
                                         ctx=ast.Load())
                return ast.copy_location(base, attribute)
            return attribute

    try:
        tree = ast.parse(ast.unparse(node), mode="eval").body
        return ast.dump(Alias().visit(tree), include_attributes=False)
    except (SyntaxError, ValueError):
        return None


def _same_expression_ignoring_alias(left, right):
    """True when two conditions differ only by their local object names."""
    alias_left, alias_right = _alias_expression(left), _alias_expression(right)
    return alias_left is not None and alias_left == alias_right


def _negated_expression(node):
    """The condition's negation, flipping comparisons instead of wrapping."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return node.operand
    if isinstance(node, ast.Compare) and len(node.ops) == 1 \
            and len(node.comparators) == 1:
        opposite = {
            ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
            ast.Gt: ast.LtE, ast.LtE: ast.Gt,
            ast.GtE: ast.Lt, ast.Lt: ast.GtE,
        }.get(type(node.ops[0]))
        if opposite is not None:
            return ast.Compare(left=node.left, ops=[opposite()],
                               comparators=[node.comparators[0]])
    return ast.UnaryOp(op=ast.Not(), operand=node)


def _guard_expression(node):
    """A branch condition in positive form: `not a == b` is `a != b`."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _negated_expression(node.operand)
    return node


def _raise_guards(tree, error):
    """The conditions under which a body directly raises `error`."""
    return [guard for guard, _line in _raise_guard_positions(tree, error)]


def _raise_guard_positions(tree, error):
    """`(condition, raise_line)` for every direct raise of `error`."""
    guards = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        for statement in node.body:
            if isinstance(statement, ast.Raise) \
                    and _raised_name(statement) == error:
                guards.append((_guard_expression(node.test),
                               statement.lineno))
        for statement in node.orelse:
            if isinstance(statement, ast.Raise) \
                    and _raised_name(statement) == error:
                guards.append((_negated_expression(node.test),
                               statement.lineno))
    return guards


def _assigned_values(tree, target):
    """The expressions a body assigns to `target`, in source order."""
    values = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if node.value is None:
            continue
        value = ast.unparse(node.value)
        for item in targets:
            if ast.unparse(item) == target:
                values.append(value)
    return values


def _with_assignment(node, target, value):
    """A copy of `node` with the assigned field replaced by its value."""
    class Replace(ast.NodeTransformer):
        def visit_Attribute(self, item):
            if ast.unparse(item) == target:
                return ast.parse(value, mode="eval").body
            return self.generic_visit(item)
    return Replace().visit(ast.parse(ast.unparse(node), mode="eval").body)


def _precondition_match(precondition, tree):
    """The parts of a parseable precondition, or None.

    Returns `(error, check, expected, opposite, target, assigned)`: the
    exception name, the contract expression, the guard that satisfies it,
    the inverted guard, the field being compared (when it is an ordering
    comparison), and the values the body assigns to that field.
    """
    error = _last_name(precondition.get("error") or "")
    raise_when = precondition.get("raise_when")
    check = _expression(precondition.get("check") or "")
    if not error or check is None or raise_when not in ("true", "false"):
        return None
    expected = check if raise_when == "true" \
        else _negated_expression(check)
    opposite = _negated_expression(check) if raise_when == "true" else check
    target = None
    if isinstance(check, ast.Compare) and len(check.ops) == 1 \
            and isinstance(check.ops[0], (ast.Gt, ast.Lt, ast.GtE, ast.LtE)):
        target = ast.unparse(check.left)
    assigned = _assigned_values(tree, target) if target else []
    return error, check, expected, opposite, target, assigned


def _guard_satisfies(guard, expected, target, assigned):
    """True when `guard` is the contract condition, allowing the assigned
    temporary (`now > due` for `field = now; field > due`)."""
    if _same_expression(guard, expected) \
            or _same_expression_ignoring_alias(guard, expected):
        return True
    if target is None:
        return False
    return any(_same_expression(guard, _with_assignment(expected, target, value))
               or _same_expression_ignoring_alias(
                   guard, _with_assignment(expected, target, value))
               for value in assigned)


def _raise_when_complaints(tree, precondition, judge=None, body_text=""):
    """Check a comparison's polarity, when the contract states its trigger.

    `raise_when` says whether the named error fires when the condition is
    true or when it is false. A precondition such as `loan is returned`
    usually fires on true; a precondition such as `copies > 0` fires on
    false. Without that bit the same record can be rendered backwards, and
    a body can raise the right error at the wrong time while passing every
    name-and-call check.
    """
    match = _precondition_match(precondition, tree)
    if match is None:
        return []
    error, check, expected, opposite, target, assigned = match
    guards = _raise_guards(tree, error)
    if not guards:
        if _last_name(error) in _raise_names(tree):
            return [
                f"raises `{error}` without a recognized conditional guard; "
                f"the confirmed contract requires the raise when "
                f"`{precondition['check']}` is {precondition['raise_when']}"
            ]
        return []
    if any(_guard_satisfies(guard, expected, target, assigned)
           for guard in guards):
        return []
    if any(_same_expression(guard, opposite) for guard in guards):
        return [
            f"raises `{error}` when `{precondition['check']}` is "
            f"{'false' if precondition['raise_when'] == 'true' else 'true'}; "
            f"the confirmed contract raises it when the condition is "
            f"{precondition['raise_when']}"]
    # A guard that is not the contract's text may still mean the same thing
    # (a loop for `any(...)`, a local for a repeated read). Alias-equivalent
    # conditions are accepted structurally. Anything else is refused; the
    # body-writing model is never used as its own judge. An external,
    # independent `judge` may be supplied by the caller if one exists.
    reason = None
    if judge is not None:
        equivalent, reason = judge(precondition, body_text)
        if equivalent:
            return []
    return [
        f"raises `{error}` but not when `{precondition['check']}` is "
        f"{precondition['raise_when']}; the confirmed contract requires "
        "that branch"
        + (f" (equivalence check: {reason})" if reason else "")]


def _precondition_order_complaints(tree, contract):
    """Reject a check that runs after the write its value depends on.

    A live return body put the late-return check after `update_loan(...)`,
    so a refused return still saved the loan and incremented the copies.
    A precondition is checked before the write, even when it compares a
    value the body is about to assign.
    """
    assigned_targets = {effect.get("target") for effect in
                        (contract.get("effects") or [])
                        if effect.get("op") == "set" and effect.get("target")}
    writes = {}
    for effect in contract.get("effects") or []:
        if effect.get("write") and effect.get("target"):
            writes.setdefault(effect["target"], set()).add(
                _last_name(effect["write"]))
    found = []
    for precondition in contract.get("preconditions") or []:
        match = _precondition_match(precondition, tree)
        if match is None:
            continue
        error, _check, expected, _opposite, target, assigned = match
        if target is None or target not in assigned_targets:
            continue
        guard_lines = [
            line for guard, line in _raise_guard_positions(tree, error)
            if _guard_satisfies(guard, expected, target, assigned)]
        if not guard_lines:
            continue
        names = writes.get(target) or set()
        if not names:
            continue
        call_lines = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute):
                name = node.func.attr
            elif isinstance(node.func, ast.Name):
                name = node.func.id
            else:
                continue
            if name in names:
                call_lines.append(node.lineno)
        if call_lines and min(guard_lines) > min(call_lines):
            found.append(
                f"checks `{precondition['check']}` after calling "
                f"`{sorted(names)[0]}(...)`; a precondition must be checked "
                "before the write")
    return found


def _call_target_count(tree, call):
    """How many calls target the exact `Repository.method` in a contract."""
    parts = str(call).split(".")
    repo_name, method_name = ((parts[-2], parts[-1]) if len(parts) >= 2
                              else (None, _last_name(call)))
    count = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == method_name):
            continue
        if repo_name is None or _repo_name(node.func.value) == repo_name:
            count += 1
    return count


def _contract_complaints(tree, contract, judge=None, body_text=""):
    """Check the human-confirmed method contract, using only its vocabulary.

    Every target, call, error and field below comes from the record. This
    function has no `copies`, `return_date`, `stock_qty` or `book` in it; the
    same checks serve a library return and a factory consumption.
    """
    if not isinstance(contract, dict):
        return []
    found = []
    text = ast.unparse(tree)
    calls = _call_names(tree)
    raises = _raise_names(tree)

    for effect in contract.get("effects") or []:
        target = effect.get("target") or ""
        field = _last_name(target)
        writes = _field_writes(tree, field)
        if not writes:
            found.append(
                f"the confirmed contract changes `{target}`, but the body "
                f"never writes `{field}`")
            continue
        op = effect.get("op")
        if op in ("increment", "decrement"):
            wanted = ast.Add if op == "increment" else ast.Sub
            matched = False
            for node, value in writes:
                if isinstance(node, ast.AugAssign) \
                        and isinstance(node.op, wanted):
                    matched = True
                    break
                for expression in _resolved_binops(tree, value):
                    if isinstance(expression.op, wanted) \
                            and (_mentions_field_resolved(
                                tree, expression.left, field)
                                 or _mentions_field_resolved(
                                     tree, expression.right, field)):
                        matched = True
                        break
                if matched:
                    break
            if not matched:
                found.append(
                    f"the confirmed contract says {op} `{target}`, but the "
                    f"body does not {op} `{field}`")
        if effect.get("write"):
            write = _last_name(effect["write"])
            if write not in calls:
                found.append(
                    f"the confirmed contract saves `{target}` with "
                    f"`{effect['write']}(...)`, but the body never calls "
                    f"`{write}`")
        if effect.get("op") == "set" and str(effect.get("value", "")).lower() \
                == "now" and not ({"now", "today", "utcnow"} & calls):
            found.append(
                f"the confirmed contract sets `{target}` to `now`, but the "
                "body never reads the current time")
        if effect.get("op") == "set":
            value = effect.get("value")
            expected, checkable = _contract_literal(value)
            checkable = checkable and str(value).lower() != "now"
            if checkable and not any(
                    _rhs_has_literal(rhs, expected, target)
                    for _node, rhs in writes):
                found.append(
                    f"the confirmed contract sets `{target}` to `{value}`, "
                    "but the body does not use that value")

    for create in contract.get("creates") or []:
        call = create.get("call")
        if call:
            times = _call_target_count(tree, call)
            if times == 0:
                found.append(
                    f"the confirmed contract creates `{create.get('class') or 'a record'}` "
                    f"through `{call}(...)`, but the body never calls "
                    f"`{call}`")
            elif times > 1:
                found.append(
                    f"the confirmed contract creates one "
                    f"`{create.get('class') or 'record'}` through "
                    f"`{call}(...)`, but the body calls "
                    f"`{call}` {times} times")

    for precondition in contract.get("preconditions") or []:
        error = precondition.get("error")
        if error and _last_name(error) not in raises:
            found.append(
                f"the confirmed contract requires `{precondition.get('check')}` "
                f"to raise `{error}`, but the body never raises it")
        if error and precondition.get("raise_when") in ("true", "false"):
            found.extend(_raise_when_complaints(
                tree, precondition, judge, body_text))

    found.extend(_precondition_order_complaints(tree, contract))

    constants = {node.value for node in ast.walk(tree)
                 if isinstance(node, ast.Constant)
                 and isinstance(node.value, str)}
    attributes = {node.attr for node in ast.walk(tree)
                  if isinstance(node, ast.Attribute)}
    for read in contract.get("reads") or []:
        entity, field = read.get("entity") or "", read.get("field") or ""
        read_found, field_found = _read_usage(tree, read)
        if not read_found:
            found.append(
                f"the confirmed contract reads `{entity}.{field}`, but the "
                f"body never reads `{entity}`")
        elif not field_found:
            found.append(
                f"the confirmed contract reads `{entity}.{field}`, but the "
                f"body never uses its `{field}`")

    keywords = {keyword.arg for node in ast.walk(tree)
                if isinstance(node, ast.Call) for keyword in node.keywords
                if keyword.arg}
    for derive in contract.get("derives") or []:
        target, value = derive.get("target") or "", derive.get("value")
        field = _last_name(target)
        # The value is carried by an assignment, a keyword (`replace(...,
        # status='overdue')`) or a mapping key; the literal must appear too.
        if not (str(value) in constants
                and (field in attributes or field in constants
                     or field in keywords)):
            found.append(
                f"the confirmed contract derives `{target}` = {value!r} on "
                "the returned records, but the body never sets it")
        saves = sorted(name for name in calls if name.startswith("update"))
        if saves:
            found.append(
                f"the confirmed contract derives `{target}` in memory only, "
                f"but the body calls `{saves[0]}`, which saves it")

    for rule in contract.get("forbid") or []:
        target, reads = rule.get("target") or "", rule.get("reads") or ""
        target_field, read_field = _last_name(target), _last_name(reads)
        for _node, value in _field_writes(tree, target_field):
            if _mentions_field(value, read_field):
                found.append(
                    rule.get("message")
                    or f"`{target}` is set from `{reads}`; the confirmed "
                       "contract forbids it")
                break
    return found


def _add_imports(text, body_text):
    """Add the imports a filled body needs; return `(text, added)`."""
    added = []
    for module in BODY_IMPORTS:
        if not re.search(rf"\b{re.escape(module)}\.", body_text):
            continue
        if re.search(rf"^import {re.escape(module)}\b", text, re.M) \
                or re.search(rf"^from {re.escape(module)}\b", text, re.M):
            continue
        lines = text.splitlines()
        anchor = max((index for index, line in enumerate(lines)
                      if re.match(r"^(?:import|from) \w", line)), default=0)
        lines.insert(anchor + 1, f"import {module}")
        text = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
        added.append(module)
    return text, added


def _method_signatures(text):
    """`Class.method(...) -> returns` lines: what a service may delegate to."""
    signatures = []
    cls = None
    for line in text.splitlines():
        match = re.match(r"^class (\w+)", line)
        if match:
            cls = match.group(1)
            continue
        match = re.match(r"^    def (\w+\(.*\)(?:\s*->\s*[^:]+)?):$", line)
        if match and cls:
            signatures.append(f"{cls}.{match.group(1)}")
    return signatures


def _spliced_candidate(text, start, end, info, body, model_name):
    """The module with the stub's raise replaced by `body`, tag rewritten."""
    lines = text.splitlines()
    replacement = []
    docstring = info.get("docstring")
    if docstring:
        replacement.append(re.sub(
            r"\[[^\]]*\]\s*(\"\"\")$",
            lambda match: f"[llm-written by {model_name} — review]"
            f"{match.group(1)}", docstring))
    replacement.extend("        " + line if line.strip() else ""
                       for line in body)
    candidate = "\n".join(lines[:start] + replacement + lines[end + 1:])
    if text.endswith("\n"):
        candidate += "\n"
    return candidate


def _attempt_fields(result):
    """The generation facts recorded beside every raw answer in the dump."""
    def number(value):
        return value if isinstance(value, (int, float)) else None

    return {
        "finish_reason": result.finish_reason,
        "tokens": result.tokens,
        "budget": result.budget,
        "truncated": result.truncated,
        "seconds": number(result.seconds),
        "decode_seconds": number(getattr(result, "decode_seconds", None)),
        "prompt_tokens": number(getattr(result, "prompt_tokens", None)),
        "cached_tokens": number(getattr(result, "cached_tokens", None)),
    }


def _first_fields(result):
    return {f"first_{key}": value
            for key, value in _attempt_fields(result).items()}


def _answered(framing, llm, prompt, label, temperature=FALLBACK_TEMPERATURE,
              seed=FALLBACK_SEED):
    """One generation, retried once with the whole room when it was truncated.

    The first attempt stops at `MAX_NEW_TOKENS`; an answer that hit that
    ceiling is not one, and the retry is what tells a model that needed
    more room from one that will never stop. Qwen3-4B-Instruct-2507 under
    raw completion filled 3584 tokens and was still mid-reasoning, then
    filled the whole 5905-token room the same way; through its chat
    template the same ask stopped at 220. A reply that is still truncated
    after the retry is kept as `truncated` and never spliced.

    `temperature` and `seed` default to the deterministic repair settings;
    the hint ask raises them to break an exact repetition.
    """
    result = framing(llm, prompt, label, temperature=temperature,
                     seed=seed)
    if result.truncated:
        room = runner.available_tokens(llm, prompt)
        if room > (result.budget or 0):
            result = framing(llm, prompt, f"{label}:retry",
                             temperature=temperature, seed=seed,
                             max_new_tokens=room)
    return result


def _equivalence_prompt(precondition, body_text):
    """The ask that compares one confirmed condition with a written body."""
    error = precondition.get("error")
    check = precondition.get("check")
    when = precondition.get("raise_when")
    return (
        "You compare a human-confirmed rule with a Python method body.\n\n"
        f"Rule: the method must raise `{error}` when this condition is "
        f"{when}:\n    {check}\n\n"
        "Method body (earlier lines may define the variables a guard uses; "
        "follow them):\n```python\n" + body_text + "\n```\n\n"
        f"Question: does the body raise `{error}` in exactly the situations "
        "where the rule says it must, no more and no fewer? Ignore the "
        "message text and any other checks. Answer NO if the body raises it "
        "under a stricter, a looser or a different condition, or if you are "
        "not sure.\n"
        "Reply with exactly two lines:\n"
        "VERDICT: YES or VERDICT: NO\n"
        "REASON: one short sentence")


def _parse_equivalence(text):
    """`(equivalent, reason)` from a judge reply; anything unclear is no."""
    verdict = re.search(r"VERDICT:\s*(YES|NO)\b", text or "", re.IGNORECASE)
    reason = re.search(r"REASON:\s*(.+)", text or "", re.IGNORECASE)
    why = reason.group(1).strip() if reason else ""
    if verdict is None:
        return False, "the judge gave no clear verdict"
    return verdict.group(1).upper() == "YES", why


def _archive_previous_dump(dump_path):
    """Move the previous raw-answer dump aside before this run overwrites it.

    The dump is the only place a truncated body survives; replacing it on the
    next invocation destroyed the evidence for a live 11k-token cancel answer.
    Keep every completed run under `llm_stub_answers_runs/` beside the latest
    `llm_stub_answers.json`.
    """
    if not os.path.isfile(dump_path):
        return None
    archive_dir = os.path.join(os.path.dirname(dump_path),
                               "llm_stub_answers_runs")
    os.makedirs(archive_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
    candidate = os.path.join(archive_dir, f"llm_stub_answers-{stamp}.json")
    suffix = 1
    while os.path.exists(candidate):
        candidate = os.path.join(
            archive_dir, f"llm_stub_answers-{stamp}-{suffix}.json")
        suffix += 1
    os.replace(dump_path, candidate)
    return candidate


def _service_entity(cls, repositories):
    """The repository entity a service class is named after, longest match."""
    found = [entity for entity in repositories
             if normalize(entity) and normalize(entity) in normalize(cls)]
    if found:
        return max(found, key=lambda entity: len(normalize(entity)))
    return cls[:-len("Service")] if cls.endswith("Service") else cls


def fill_simple_service_crud(files, ctx):
    """Replace a refused add/update service stub with direct repository CRUD.

    This is the fallback for a service method whose only job is the ordinary
    add/update of one entity. The model body is attempted first; if it still
    fails validation, the adapter facts already name the repository method and
    the parameters, so a direct delegation is mechanical rather than invented.
    Custom guards and multi-entity services are not touched.
    """
    text = files.get("services.py")
    if not isinstance(text, str):
        return files, []
    services = {item.get("service_name"): item for item in ctx.get("services") or []
                if isinstance(item, dict) and item.get("service_name")}
    repositories = {item.get("entity"): item for item in ctx.get("repositories") or []
                    if isinstance(item, dict) and item.get("entity")}
    replaced = []
    blocked = set()
    while True:
        target = next((span for span in find_stub_spans(text)
                       if span[2].get("cls") in services
                       and f"{span[2].get('cls')}.{_stub_method(span[2])}" not in blocked), None)
        if target is None:
            break
        start, end, info = target
        cls = info.get("cls")
        method = _stub_method(info)
        lowered = normalize(method)
        label = f"{cls}.{method}"
        if not lowered.startswith(("add", "create", "update", "delete",
                                   "remove")):
            blocked.add(label)
            continue
        entity = _service_entity(cls, repositories)
        repo = repositories.get(entity)
        if repo is None:
            blocked.add(label)
            continue
        repo_name = repo.get("interface_name") or f"{entity}Repository"
        if lowered.startswith(("add", "create")):
            wanted = "create"
        elif lowered.startswith(("update", "edit")):
            wanted = "update"
        else:
            wanted = "delete"
        repo_method = next((item for item in repo.get("methods") or []
                            if isinstance(item, dict)
                            and normalize(item.get("name") or "") == wanted), None)
        service = services[cls]
        service_method = next((item for item in service.get("methods") or []
                               if isinstance(item, dict) and item.get("name") == method), {})
        if repo_method is None:
            blocked.add(label)
            continue
        params = [item.get("name") for item in repo_method.get("params") or []
                  if isinstance(item, dict) and item.get("name")]
        service_params = [item.get("name") for item in service_method.get("params") or []
                          if isinstance(item, dict) and item.get("name")]
        pairs = []
        used = set()
        for name in service_params:
            available = [p for p in params if p not in used]
            target = name if name in available else codegen.bind_field(
                available, name)
            if target is None:
                lowered_name = name.lower()
                for prefix in ("new_", "updated_", "current_"):
                    if lowered_name.startswith(prefix):
                        target = codegen.bind_field(
                            [p for p in params if p not in used],
                            name[len(prefix):])
                        if target is not None:
                            break
            if target is None:
                # A duplicate spelling (`product_name` beside `name`) or an
                # auxiliary value the repository does not take is not a reason
                # to leave the whole method stubbed.
                continue
            pairs.append((target, name))
            used.add(target)
        if not pairs and params:
            blocked.add(label)
            continue
        args = ", ".join(f"{target}={name}" for target, name in pairs)
        body = [f"return self._repos[{repo_name!r}].{wanted}({args})"]
        candidate = _spliced_candidate(text, start, end, info, body,
                                       "generator-mechanical-fallback")
        try:
            compile(candidate, "services.py", "exec")
        except SyntaxError:
            break
        text = candidate
        replaced.append(f"{cls}.{method}")
        if len(replaced) > 64:
            break
    files["services.py"] = text
    return files, replaced

def _dict_record(expr="record"):
    return (f"vars({expr}) if hasattr({expr}, '__dict__') else {expr}")


def fill_simple_service_reads(files, ctx):
    """Fill service read/list stubs from the repository that owns the entity.

    The generator can derive these from the names and signatures alone:
    `get_all_<entity>` is `read_all`, `get_<entity>_by_id` is the repository's
    one-row read, `get_<entity>_by_<field>` is the matching finder, and a
    multi-key lookup is `read_all` over the matching parameters. Mapping
    returns are converted to dicts; list-of-mapping returns convert each row.
    """
    text = files.get("services.py")
    if not isinstance(text, str):
        return files, []
    services = {item.get("service_name"): item for item in ctx.get("services") or []
                if isinstance(item, dict) and item.get("service_name")}
    repositories = {item.get("entity"): item for item in ctx.get("repositories") or []
                    if isinstance(item, dict) and item.get("entity")}
    replaced = []
    blocked = set()
    while True:
        target = next((span for span in find_stub_spans(text)
                       if span[2].get("cls") in services
                       and f"{span[2].get('cls')}.{_stub_method(span[2])}" not in blocked), None)
        if target is None:
            break
        start, end, info = target
        cls = info.get("cls")
        method = _stub_method(info)
        label = f"{cls}.{method}"
        lowered = normalize(method)
        if not lowered.startswith(("get", "read", "find", "list")):
            blocked.add(label)
            continue
        entity = _service_entity(cls, repositories)
        repo = repositories.get(entity)
        if repo is None:
            blocked.add(label)
            continue
        repo_name = repo.get("interface_name") or f"{entity}Repository"
        service = services[cls]
        service_method = next((item for item in service.get("methods") or []
                               if isinstance(item, dict) and item.get("name") == method), {})
        params = [item.get("name") for item in service_method.get("params") or []
                  if isinstance(item, dict) and item.get("name")]
        annotation = _return_annotation(info).strip().lower()
        mapping = annotation.startswith(("dict", "mapping"))
        list_mapping = annotation.startswith(("list[dict", "list[mapping"))
        list_return = annotation.startswith("list")

        def crud(kind):
            return next((item for item in repo.get("methods") or []
                         if isinstance(item, dict)
                         and codegen.classify_crud(item.get("name") or "") == kind),
                        None)

        def finder(field):
            wanted = normalize(field)
            return next((item for item in repo.get("methods") or []
                         if isinstance(item, dict) and wanted
                         and wanted in normalize(item.get("name") or "")
                         and normalize(item.get("name") or "").startswith(
                             ("find", "get", "readone"))), None)

        body = None
        if not params:
            read = crud("read_all")
            if read is not None:
                call = f"self._repos[{repo_name!r}].{read['name']}()"
                if list_mapping:
                    body = [f"return [{_dict_record('item')} for item in {call}]"]
                elif mapping:
                    body = [f"records = {call}",
                            "record = records[0] if records else None",
                            "if record is None:",
                            "    return None",
                            f"return {_dict_record()}"]
                else:
                    body = [f"return {call}"]
        elif len(params) == 1:
            key = params[0]
            read = None
            call = None
            if lowered.endswith("byid") or normalize(key).endswith("id"):
                read = crud("read_one") or next(
                    (item for item in repo.get("methods") or []
                     if isinstance(item, dict)
                     and normalize(item.get("name") or "").startswith("readone")),
                    None)
                if read is not None:
                    call = f"self._repos[{repo_name!r}].{read['name']}({key})"
            if call is None:
                field = key[:-3] if key.endswith("_id") else key
                found = finder(field)
                if found is not None:
                    call = f"self._repos[{repo_name!r}].{found['name']}({key})"
            if call is not None:
                if mapping:
                    body = [f"record = {call}",
                            "if record is None:",
                            "    return None",
                            f"return {_dict_record()}"]
                elif list_return:
                    body = [f"return {call}"]
                else:
                    body = [f"return {call}"]
        else:
            read = crud("read_all")
            if read is not None:
                repo_params = [item.get("name") for item in read.get("params") or []
                               if isinstance(item, dict) and item.get("name")]
                pairs = []
                for name in params:
                    target_param = codegen.bind_field(repo_params, name)
                    if target_param is not None:
                        pairs.append((target_param, name))
                call = (f"self._repos[{repo_name!r}].{read['name']}("
                        + ", ".join(f"{target}={source}"
                                    for target, source in pairs) + ")")
                body = [f"records = {call}",
                        "record = records[0] if records else None",
                        "if record is None:",
                        "    return None",
                        f"return {_dict_record()}" if mapping
                        else "return record"]
        if body is None:
            blocked.add(label)
            continue
        candidate = _spliced_candidate(text, start, end, info, body,
                                       "generator-read-fallback")
        try:
            compile(candidate, "services.py", "exec")
        except SyntaxError:
            blocked.add(label)
            continue
        text = candidate
        replaced.append(label)
    files["services.py"] = text
    return files, replaced


def fill_import_service_bodies(files, ctx):
    """Fill a simple list/dict import stub from the entity repository."""
    text = files.get("services.py")
    if not isinstance(text, str):
        return files, []
    services = {item.get("service_name"): item for item in ctx.get("services") or []
                if isinstance(item, dict) and item.get("service_name")}
    repositories = {item.get("entity"): item for item in ctx.get("repositories") or []
                    if isinstance(item, dict) and item.get("entity")}
    replaced = []
    blocked = set()
    while True:
        target = next((span for span in find_stub_spans(text)
                       if span[2].get("cls") in services
                       and f"{span[2].get('cls')}.{_stub_method(span[2])}" not in blocked), None)
        if target is None:
            break
        start, end, info = target
        cls = info.get("cls")
        method = _stub_method(info)
        label = f"{cls}.{method}"
        if "import" not in normalize(method):
            blocked.add(label)
            continue
        service = services[cls]
        prefix = cls.replace("Service", "")
        repo = next((item for entity, item in repositories.items()
                     if normalize(entity) and normalize(prefix).startswith(normalize(entity))), None)
        if repo is None:
            blocked.add(label)
            continue
        repo_name = repo.get("interface_name") or f"{repo.get('entity')}Repository"
        create = next((item for item in repo.get("methods") or []
                       if isinstance(item, dict) and normalize(item.get("name") or "") == "create"), None)
        if create is None:
            blocked.add(label)
            continue
        fields = [item.get("name") for item in create.get("params") or []
                  if isinstance(item, dict) and item.get("name")]
        method_def = next((item for item in service.get("methods") or []
                           if isinstance(item, dict) and item.get("name") == method), {})
        params = [item.get("name") for item in method_def.get("params") or []
                  if isinstance(item, dict) and item.get("name")]
        if not params:
            blocked.add(label)
            continue
        source = codegen.sanitize(params[0], "data")
        body = [
            f"for item in ({source} or []):",
            "    if not isinstance(item, dict):",
            "        return False",
            f"    self._repos[{repo_name!r}].create(**{{name: item.get(name) for name in {fields!r}}})",
            "return True",
        ]
        candidate = _spliced_candidate(text, start, end, info, body,
                                       "generator-import-fallback")
        try:
            compile(candidate, "services.py", "exec")
        except SyntaxError:
            blocked.add(label)
            continue
        text = candidate
        replaced.append(label)
    files["services.py"] = text
    return files, replaced


def fill_contract_create_bodies(files, ctx):
    """Write a refused create from its create/precondition contract.

    The contract names the repository call and, when the condition is Python,
    the guard expression verbatim. This is the same information the model gets;
    the fallback is used only when the model body still fails validation, and
    only for create methods with a concrete target call.
    """
    text = files.get("services.py")
    if not isinstance(text, str):
        return files, []
    contracts = ctx.get("contracts") or []
    if isinstance(contracts, dict):
        contracts = [{"holder": holder, "method": method, **(record or {})}
                     for (holder, method), record in contracts.items()
                     if isinstance(record, dict)]
    by_label = {(item.get("holder"), item.get("method")): item
                for item in contracts if isinstance(item, dict)}
    repositories = {item.get("interface_name") or item.get("entity"): item
                    for item in ctx.get("repositories") or []
                    if isinstance(item, dict)}
    services = {item.get("service_name"): item for item in ctx.get("services") or []
                if isinstance(item, dict) and item.get("service_name")}
    replaced = []
    for span in list(find_stub_spans(text)):
        start, end, info = span
        holder, method_name = info.get("cls"), _stub_method(info)
        if not holder or not method_name.lower().startswith(("create", "add")):
            continue
        contract = by_label.get((holder, method_name))
        if not contract or not contract.get("creates"):
            continue
        creates = contract["creates"][0]
        target = str(creates.get("call") or "")
        if "." not in target:
            continue
        repo, repo_method = target.split(".", 1)
        if repo not in repositories:
            continue
        service = services.get(holder) or {}
        method = next((item for item in service.get("methods") or []
                       if isinstance(item, dict) and item.get("name") == method_name), {})
        repo_def = next((item for item in repositories[repo].get("methods") or []
                         if isinstance(item, dict) and item.get("name") == repo_method), {})
        params = {item.get("name") for item in repo_def.get("params") or []
                  if isinstance(item, dict) and item.get("name")}
        method_params = [item for item in method.get("params") or []
                         if isinstance(item, dict) and item.get("name")]
        names = [item.get("name") for item in method_params
                 if item.get("name") in params]
        if len(names) != len(method_params):
            # A create whose single input is a request/DTO object still has a
            # concrete repository call. Map the object's declared fields to the
            # repository parameters instead of leaving an unreachable stub.
            if len(method_params) == 1 and names == []:
                source = codegen.sanitize(method_params[0]["name"], "param")
                allowed = sorted(params)
                lines = [
                    f"if {source} is None:",
                    "    raise ValueError('missing create payload')",
                    f"values = {source} if isinstance({source}, dict) else vars({source})",
                    f"kwargs = {{key: value for key, value in values.items() if key in {allowed!r}}}",
                    f"return self._repos[{repo!r}].{repo_method}(**kwargs)",
                ]
                candidate = _spliced_candidate(
                    text, start, end, info, lines,
                    "generator-contract-dto-fallback")
                try:
                    compile(candidate, "services.py", "exec")
                except SyntaxError:
                    continue
                text = candidate
                replaced.append(f"{holder}.{method_name}")
                continue
            continue
        lines = []
        valid = True
        for precondition in contract.get("preconditions") or []:
            if not isinstance(precondition, dict):
                continue
            check = precondition.get("check")
            error = precondition.get("error")
            when = precondition.get("raise_when")
            if not isinstance(check, str) or not isinstance(error, str)                     or when not in ("true", "false"):
                continue
            try:
                compile(check, "<contract>", "eval")
            except SyntaxError:
                continue
            condition = check if when == "true" else f"not ({check})"
            lines += [f"if {condition}:",
                      f"    raise errors.{error}('confirmed precondition failed')"]
        args = ", ".join(f"{name}={name}" for name in names)
        lines.append(f"return self._repos[{repo!r}].{repo_method}({args})")
        candidate = _spliced_candidate(text, start, end, info, lines,
                                       "generator-contract-fallback")
        try:
            compile(candidate, "services.py", "exec")
        except SyntaxError:
            continue
        text = candidate
        replaced.append(f"{holder}.{method_name}")
    files["services.py"] = text
    return files, replaced


def _public_methods(methods):
    """Declared methods a body may call (no dunder lifecycle hooks)."""
    return [name for name in methods
            if not (name.startswith("__") and name.endswith("__"))]


def _repository_primary_key(references_text, repo):
    """The `PK` class attribute a repository declares, or `id`."""
    inside = False
    for line in (references_text or "").splitlines():
        if re.match(rf"^class {re.escape(repo)}\b", line):
            inside = True
            continue
        if inside and re.match(r"^class \w", line):
            break
        if inside:
            match = re.match(r"\s+PK\s*=\s*['\"](\w+)['\"]", line)
            if match:
                return match.group(1)
    return "id"


def _repository_returns(references_text):
    """`{(class, method): return annotation}` from the repositories source."""
    returns = {}
    try:
        tree = ast.parse(references_text or "")
    except SyntaxError:
        return returns
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                returns[(node.name, item.name)] = (
                    ast.unparse(item.returns) if item.returns else "")
    return returns


def _model_for_local(name, files):
    """The model class a local variable name denotes, when unambiguous."""
    classes = sorted(_class_names(files.get("models.py") or ""))
    wanted = normalize(name)
    for cls in classes:
        flat = normalize(cls)
        if flat == wanted or flat + "s" == wanted or wanted + "s" == flat:
            return cls
    return None


def _repository_for_model(model, signatures):
    """The repository class whose entity name matches `model`."""
    for owner in sorted({owner for owner, _method in signatures}):
        base = re.sub(r"Repository$", "", owner)
        if model and normalize(base) == normalize(model):
            return owner
    return None


def _lookup_replacement(signatures, repo, keyword):
    """A declared read/find method on `repo` that accepts `keyword`."""
    candidates = []
    for (owner, method), params in signatures.items():
        if owner != repo or method == "read_one":
            continue
        if method.startswith(("create", "delete", "update")):
            continue
        if params is not None and keyword not in params:
            continue
        score = 0
        if method == "read_all":
            score += 5
        if keyword in method:
            score += 3
        if method.startswith(("read", "find", "get", "list", "search")):
            score += 2
        candidates.append((score, method, params))
    if not candidates:
        return None
    _score, method, params = sorted(candidates,
                                    key=lambda item: (-item[0], item[1]))[0]
    return method, params


def _first_record_usage(repo, method, returns):
    """How to use a declared finder's result: a record or a list."""
    annotation = returns.get((repo, method), "")
    if re.search(r"\b(?:list|List|Sequence|Iterable|set|Set|tuple|Tuple)\b",
                 annotation):
        return "keep `records[0] if records else None` from the returned list"
    return "use the record it returns"


def _persistence_hint(object_name, field, signatures, references_text, files):
    """A concrete repository call that would save one changed field."""
    model = _model_for_local(object_name, files)
    repo = _repository_for_model(model, signatures) if model else None
    if repo is None:
        return None
    methods = _public_methods(sorted({method for (owner, method) in signatures
                                      if owner == repo}))
    update = next((method for method in methods
                   if method == "update" or method.startswith("update_")),
                  None)
    primary = _repository_primary_key(references_text, repo)
    if update is None:
        # No declared write can save the change. A hint that merely lists
        # the other methods invited a live answer to call `create` instead
        # and duplicate the record; leaving the stub is the honest result.
        return None
    params = signatures.get((repo, update))
    if params is not None and field not in params:
        return (f"`{repo}.{update}` declares "
                f"{', '.join(f'`{p}`' for p in params)}; it does not declare "
                f"`{field}`. Use a declared field instead of "
                f"`{object_name}.{field}`.")
    return (f"`{object_name}.{field} = ...` only changes a dataclass copy. "
            f"Save it with `self._repos['{repo}'].{update}("
            f"{primary}={object_name}.{primary}, {field}=<new value>)`.")


def _hints_for_complaint(complaint, signatures, references_text, files):
    """Concrete corrections derived from the declared repository API."""
    if not signatures:
        return []
    methods_by_repo = {}
    for repo, method in signatures:
        methods_by_repo.setdefault(repo, set()).add(method)
    for repo in methods_by_repo:
        methods_by_repo[repo] = set(_public_methods(methods_by_repo[repo]))
    returns = _repository_returns(references_text)
    hints = []

    match = re.search(
        r"passes keyword `([^`]+)` to `(\w+)\.(\w+)`, whose declared "
        r"parameter is", complaint)
    if match:
        keyword, repo, method = match.groups()
        params = signatures.get((repo, method))
        if method == "update" or method.startswith("update_"):
            primary = _repository_primary_key(references_text, repo)
            if params is None or primary in params:
                record = re.sub(r"_id$", "", keyword) or "record"
                hints.append(
                    f"`{repo}.{method}` does not declare `{keyword}`. It "
                    f"takes the primary key as `{primary}`; call "
                    f"`self._repos['{repo}'].{method}("
                    f"{primary}={record}.{primary}, <field>=<value>)` with "
                    "the field keywords it declares.")
                return hints
        replacement = _lookup_replacement(signatures, repo, keyword)
        if replacement:
            name, _params = replacement
            hints.append(
                f"`{repo}.{method}` does not accept `{keyword}`. Look the "
                f"record up with `self._repos['{repo}'].{name}("
                f"{keyword}={keyword})`, then "
                f"{_first_record_usage(repo, name, returns)}.")
            return hints
        if (repo, "read_all") in signatures:
            hints.append(
                f"`{repo}.{method}` does not accept `{keyword}`. Read every "
                f"row with `self._repos['{repo}'].read_all()` and keep the "
                f"first record whose `{keyword}` field equals `{keyword}`, "
                "filtering in Python.")
        else:
            declared = ", ".join(f"`{name}`" for name in
                                 sorted(methods_by_repo.get(repo, ())))
            hints.append(
                f"`{repo}.{method}` does not accept `{keyword}`. `{repo}` "
                f"declares only {declared}; there is no declared finder for "
                f"`{keyword}`.")
        return hints

    match = re.search(
        r"calls `(\w+)\.(\w+)\(\.\.\.\)`, but ", complaint)
    if match:
        repo, method = match.groups()
        if method.startswith(("update", "save", "delete", "create")):
            # A missing write method has no safe substitute. Listing the
            # other methods here made a live answer call `create` to stand
            # in for an update and duplicate the record; keep the stub.
            return hints
        declared = sorted(methods_by_repo.get(repo, ()))
        if declared:
            reads = [name for name in declared
                     if name.startswith(("read", "find", "get", "list",
                                         "search"))
                     and re.search(r"\b(?:list|List|Sequence|Iterable|set|Set|"
                                   r"tuple|Tuple)\b",
                                   returns.get((repo, name), ""))]
            hint = (f"`{repo}` declares only "
                    + ", ".join(f"`{name}`" for name in declared)
                    + f". Do not call `{method}`.")
            if reads:
                hint += (" Use a declared collection read ("
                         + ", ".join(f"`{name}`" for name in reads)
                         + ") and filter its result in Python.")
            else:
                hint += " There is no declared collection finder on this repository."
            hints.append(hint)
        else:
            hints.append(f"`{repo}` declares no method `{method}`; use only "
                         "the methods the module shows.")
        return hints

    match = re.search(
        r"`(\w+)\.(\w+)` is changed, but `\w+` is never passed to an "
        r"update_\* method", complaint) \
        or re.search(
            r"changes `(\w+)\.(\w+)` in memory but never calls a repository "
            r"update", complaint) \
        or re.search(
            r"the confirmed contract changes `(\w+)\.(\w+)`, but the body "
            r"never writes", complaint)
    if match:
        hint = _persistence_hint(match.group(1), match.group(2),
                                 signatures, references_text, files)
        if hint:
            hints.append(hint)
        return hints

    match = re.search(
        r"raises `(\w+)` but not when (.+?) is false; the confirmed "
        r"contract requires that branch", complaint)
    if match:
        error, condition = match.groups()
        condition = condition.replace("`", "")
        error_names = _class_names(files.get("errors.py") or "")
        raised = f"errors.{error}" if error in error_names else error
        hints.append(
            f"Add the contract guard before any create/update: "
            f"`if not ({condition}): raise {raised}(...)`.")
        return hints

    match = re.search(
        r"`create\(\.\.\.\)` runs before `raise (\w+)\(\.\.\.\)`", complaint)
    if match:
        raise_name = match.group(1)
        error_names = _class_names(files.get("errors.py") or "")
        raised = f"errors.{raise_name}" if raise_name in error_names \
            else raise_name
        hints.append(
            "Move the guard before `create`: test the blocked condition "
            f"first, raise `{raised}` when it holds, and call `create` only "
            "after the guard passes.")
        return hints

    return hints


def _repair_hints(complaints, info, references_text, files):
    """Concrete corrections for the exact refusals, from the declared API.

    The repair ask already quotes what was wrong. A small model still has to
    infer the replacement call from that negative statement, and a live run
    repeated `read_one(tracking_code=...)` twice. These hints name the
    declared method and keyword that do work; they add no acceptance rule,
    so the next answer is judged by the same checks.
    """
    signatures = _signature_parameters(references_text)
    if not signatures:
        return []
    hints, seen = [], set()
    for complaint in complaints or ():
        for hint in _hints_for_complaint(str(complaint), signatures,
                                         references_text, files):
            if hint not in seen:
                seen.add(hint)
                hints.append(hint)
    return hints[:6]


def fill_stubs(files, model_path, requirements, out=print, dump_path=None,
               context=DEFAULT_STUB_CONTEXT, contracts=None, repairs_by_method=None):
    """Ask the model for the bodies the mechanical emitter refused.

    Best-effort by design: the mechanical set is already final and honest,
    so a missing model or an answer that still fails leaves the stub in
    place and says why. Every accepted body passes the module's `compile`,
    only touches `self.<name>`, `self._store.<name>`, `models.<name>` and
    `errors.<name>` names the sibling modules actually define, and breaks
    none of the API facts the prompt states (`_body_complaints`); a body
    that fails either gets up to two repair asks quoting the complaints
    back. It gains any import it uses, is spliced by re-finding the stub
    in the current text (an import added for a lower body moves every stub
    above it), and is tagged in its docstring as LLM-written — nothing here
    verifies behavior, and only reading the body (and running it) can.

    The ask is a free conversation, so it goes through the model's chat
    template when the GGUF carries one (`runner.generate_chat`); raw
    continuation makes an instruct model reason at the document instead of
    answering (see the runner). An answer that is still truncated after one
    retry with the whole room is never spliced — it is kept as `truncated`
    in the dump, because a cut-off body compiles and can still be wrong.
    The body-writing model is never asked to judge its own answer. Alternate
    guards are accepted only by deterministic structural equivalence; a
    caller may pass an independent judge elsewhere, but this pass does not
    synthesize one from the writer.
    `context` controls what the ask shows besides the task rules, the
    requirements and the module text. `contracts` are the human-confirmed
    method records loaded from `method_contracts.json`; a matching record
    adds its domain facts to the exact ask and every context checks the
    accepted body against it. No matching record means the old behavior:
    the requirement and the generic API checks only. `full` adds the repository signatures
    and the API facts (model fields and their types, error names, the date
    rule, the allowed imports); `honest` adds the same surfaces with the
    facts corrected where a live run proved them wrong (truthful
    `read_one_*`, one ISO date rule, errors as a vocabulary, delegation
    and search-order hints); `exact` adds the honest facts but shows
    `models.py` as code instead of a field summary, and repeats the
    target's signature and return dataclass above the ask; `minimal`
    omits the facts — the experiment that showed which were load-bearing.
    Returns `[(label, status, note)]`, one row per refused stub, `status`
    `written` or `kept`. With `dump_path`, every raw answer lands there as
    JSON — both attempts when a repair was asked, with `finish_reason`,
    `tokens`, `budget`, `truncated`, `seconds`, `decode_seconds`,
    `prompt_tokens` and `cached_tokens` beside each, so the refusal, the
    correction and where the time went can be read instead of guessed at.
    """
    targets = [(name, find_stub_spans(files[name])) for name in STUB_FILES
               if isinstance(files.get(name), str)]
    todo = sum(len(spans) for _name, spans in targets)
    if not todo:
        return []
    model_name = os.path.basename(model_path)
    try:
        llm = runner.load_model(model_path, logits_all=False, quiet=True)
    except Exception as error:  # missing file or missing runtime: stubs stand
        return [(f"{todo} refused stub(s)", "kept",
                 f"the model would not load ({error})")]
    store_names = {match.group(1) for match in
                   re.finditer(r"^    def (\w+)", files.get("store.py") or "",
                               re.M)}
    model_names = _class_names(files.get("models.py") or "")
    error_names = _class_names(files.get("errors.py") or "")
    # The free ask is conversation-shaped: an instruct model continued as
    # raw text reasons at the document instead of answering it (probe:
    # Qwen3-4B-Instruct-2507 filled every raw budget and was still
    # mid-sentence). The chat template answers when the GGUF has one.
    framing = (runner.generate_chat if runner.has_chat_template(llm)
               else runner.generate_free)
    framing_name = ("chat template" if framing is runner.generate_chat
                    else "no chat template: raw continuation")
    if context == "minimal":
        framing_name += "; minimal context: requirements + module only"
    elif context == "honest":
        framing_name += "; honest context: references + corrected facts"
    elif context == "exact":
        framing_name += "; exact context: models as code + local contract"
    out(f"llm: {todo} refused stub(s) — {model_name} writes them body "
        f"by body ({framing_name})")
    rows, dumped = [], []

    for filename, spans in targets:
        text = files[filename]
        references = ()
        if filename == "services.py" and context != "minimal":
            references = _method_signatures(files.get("repositories.py") or "")
        if context == "exact":
            api = _exact_api_reference(files, filename)
        elif context == "honest":
            api = _honest_api_reference(files, filename)
        elif context == "full":
            api = _api_reference(files, filename)
        else:
            api = ()
        for planned in reversed(spans):
            # Re-find the span in the current text before every splice: a
            # body that adds an import lands at the top of the file and
            # moves every stub above it, and a stale span then cuts into
            # the wrong lines and leaves the stub's own reason behind —
            # the live `borrow_book` refusal blamed the model for exactly
            # that.
            label = f"{planned[2]['cls']}.{_stub_method(planned[2])}"
            span = next((found for found in find_stub_spans(text)
                         if f"{found[2]['cls']}.{_stub_method(found[2])}"
                         == label), None)
            if span is None:
                note = "the stub is no longer in the module"
                rows.append((label, "kept", note))
                dumped.append({"label": label, "status": "kept",
                               "note": note, "answer": None})
                continue
            start, end, info = span
            info["file"] = filename
            requirement = _requirements_line(requirements,
                                             _stub_method(info))
            method_contract = contract_for(
                contracts, info["cls"], _stub_method(info))
            target_contract = (
                _target_contract(info, files, requirements,
                                 contract=method_contract)
                if context == "exact" or method_contract else ())
            out(f"llm: {label} ...")

            keyword_changes = []

            def attempt(raw):
                """One raw answer as `(candidate, problems, body)`."""
                nonlocal keyword_changes
                body = _qualify_error_names(_clean_body(raw), error_names)
                body = _normalise_repository_returns(body, info, filename)
                body = _normalise_create_return_usage(
                    body, files.get("repositories.py") or "")
                body = _normalise_store_calls(body)
                body = _add_collection_creates(
                    body, method_contract, info, files)
                body, keyword_changes = _normalise_repository_keywords(
                    body, files.get("repositories.py") or "")
                refusal = _body_refusal(body, _module_names(text),
                                        store_names, model_names, error_names)
                problems = [refusal] if refusal else _body_complaints(
                    body, info, text, files.get("repositories.py") or "",
                    files, requirement=requirement, contract=method_contract)
                if _answer_continued(raw):
                    problems.insert(
                        0, "the answer continued after the body with "
                           "reasoning or another candidate body; reply with "
                           "only the final body")
                if problems:
                    return None, problems, body
                candidate = _spliced_candidate(text, start, end, info, body,
                                               model_name)
                try:
                    compile(candidate, filename, "exec")
                except SyntaxError as error:
                    culprit = ""
                    culprit_lines = candidate.splitlines()
                    if error.lineno and error.lineno <= len(culprit_lines):
                        culprit = culprit_lines[error.lineno - 1][:70]
                    return None, [f"the body does not compile ({error.msg}"
                                  + (f"; line {error.lineno} {culprit!r}"
                                     if culprit else "") + ")"], body
                return candidate, [], body

            repair = (repairs_by_method or {}).get(
                (info["cls"], _stub_method(info)))
            prompt = stub_prompt(
                requirements, text, info, references, api,
                previous=(repair.get("previous") if repair else None),
                complaints=(repair.get("complaints") or [] if repair else ()),
                context=context, contract=target_contract)
            try:
                result = _answered(framing, llm, prompt, f"stub:{label}")
            except Exception as error:  # one failed call keeps one stub
                note = f"the model failed ({error})"
                rows.append((label, "kept", note))
                dumped.append({"label": label, "status": "kept",
                               "note": note, "answer": None})
                continue
            if result.truncated:
                # A cut-off answer was judged as complete before this check
                # and its prose was spliced into the module.
                note = (f"the answer was cut off at the {result.budget}-token "
                        "ceiling")
                rows.append((label, "kept", note))
                dumped.append({"label": label, "status": "kept", "note": note,
                               "answer": result.text,
                               **_attempt_fields(result)})
                continue
            first_answer = result.text
            first_result = result
            candidate, problems, body = attempt(result.text)
            used_final = False
            repaired_from_final = False
            if _answer_continued(result.text):
                final_block = _last_code_block(result.text)
                if final_block:
                    candidate, problems, body = attempt(final_block)
                    if problems:
                        repaired_from_final = True
                    else:
                        used_final = True
                        out(f"llm: {label} used its final block "
                            "(the first was a draft)")
            extra = {}
            if problems:
                initial_problems = list(problems)
                # One complaint per ask when there are several: a small
                # model that repeats a body with two independent mistakes
                # (two wrong repository keywords) can still correct one
                # when the repair names only that one. A single complaint
                # gets a second ask only when the first repair introduces a
                # different complaint (a late check moved after the write);
                # repeating the same complaint ends the loop.
                max_repairs = 2
                repairs = 0
                kept_note = None
                hint_ask = False
                while problems and repairs < max_repairs:
                    repairs += 1
                    ask = f"repair ask {repairs}"
                    out(f"llm: {label} refused ({problems[0]}) — {ask}")
                    pending = (problems[:1] if len(problems) > 1
                               else problems)
                    hints = _repair_hints(
                        pending, info, files.get("repositories.py") or "",
                        files)
                    # Quote the body that was judged, not the raw answer: a
                    # reasoning transcript is both huge (the repair ask then
                    # no longer fits the context) and not what the
                    # complaints are about.
                    repair = stub_prompt(
                        requirements, text, info, references, api,
                        previous="\n".join(body) or None,
                        complaints=pending, context=context,
                        contract=target_contract, hints=hints)
                    try:
                        result = _answered(framing, llm, repair,
                                           f"stub:{label}:repair")
                    except Exception as error:  # the stub stands, said aloud
                        kept_note = (f"the model failed on the repair ask "
                                     f"({error})")
                        break
                    if result.truncated:
                        kept_note = (
                            "still refused: the repair answer was cut off at "
                            f"the {result.budget}-token ceiling")
                        break
                    candidate, second, body = attempt(result.text)
                    if second:
                        problems = second
                        if set(second) == set(pending):
                            break
                    else:
                        problems = []
                if problems and kept_note is None:
                    # One last ask with the concrete correction the repair
                    # asks lacked. The same checks judge the answer; a
                    # different seed breaks the exact repetition that ended
                    # the deterministic loop.
                    hints = _repair_hints(
                        problems, info, files.get("repositories.py") or "",
                        files)
                    if hints:
                        hint_ask = True
                        out(f"llm: {label} refused ({problems[0]}) — "
                            "hint ask")
                        repair = stub_prompt(
                            requirements, text, info, references, api,
                            previous="\n".join(body) or None,
                            complaints=problems, context=context,
                            contract=target_contract, hints=hints)
                        try:
                            hint_result = _answered(
                                framing, llm, repair,
                                f"stub:{label}:hint",
                                temperature=HINT_TEMPERATURE,
                                seed=HINT_SEED)
                        except Exception as error:
                            kept_note = ("the model failed on the hint ask "
                                         f"({error})")
                        else:
                            if hint_result.truncated:
                                kept_note = (
                                    "still refused: the hint answer was cut "
                                    f"off at the {hint_result.budget}-token "
                                    "ceiling")
                            else:
                                candidate, hint_problems, body = attempt(
                                    hint_result.text)
                                result = hint_result
                                problems = hint_problems
                if problems:
                    note = kept_note or ("still refused: "
                                         + "; ".join(problems))
                    rows.append((label, "kept", note))
                    dumped.append({"label": label, "status": "kept",
                                   "note": note, "answer": result.text,
                                   "first_answer": first_answer,
                                   "complaints": initial_problems,
                                   "second_complaints": problems,
                                   "repairs": repairs,
                                   "hint_ask": hint_ask,
                                   **_first_fields(first_result),
                                   **_attempt_fields(result)})
                    continue
                note = ("repaired after the hint ask: " if hint_ask
                        else "repaired: ") + "; ".join(initial_problems)
                extra = {"first_answer": first_answer,
                         "complaints": initial_problems,
                         "repairs": repairs,
                         **_first_fields(first_result)}
                if hint_ask:
                    extra["hint_ask"] = True
                if repaired_from_final:
                    extra["repair_draft"] = "final_block"
            else:
                note = ("used the final block of a deliberating answer"
                        if used_final else "")
                if used_final:
                    extra = {"first_answer": first_answer,
                             "used_final_block": True,
                             **_first_fields(first_result)}
            text, added = _add_imports(candidate, "\n".join(body))
            if added:
                note = "; ".join(filter(None,
                                        [note,
                                         "added import " + ", ".join(added)]))
            if keyword_changes:
                note = "; ".join(filter(None, [
                    note,
                    "passed the arguments of "
                    + ", ".join(sorted(set(keyword_changes)))
                    + " positionally to match the declared parameter"]))
            rows.append((label, "written", note))
            entry = {"label": label, "status": "written", "note": note,
                     "answer": result.text}
            entry.update(extra)
            entry.update(_attempt_fields(result))
            dumped.append(entry)
        files[filename] = text
    for entry in dumped:
        entry["context"] = context
    if dump_path and dumped:
        archived = _archive_previous_dump(dump_path)
        if archived:
            out(f"llm: previous raw answers archived -> {archived}")
        with open(dump_path, "w", encoding="utf-8") as handle:
            json.dump(dumped, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        out(f"llm: raw answers -> {dump_path}")
    return rows


def repair_invented_state_guards(files, ctx):
    """Remove a state guard only when a human-confirmed contract says so.

    A missing or inferred contract is not evidence that a guard is invented;
    it may simply be an incomplete extraction. Preserve the guard unless a
    contract for the same holder/method was reviewed by a human and declares
    no preconditions at all. A reviewed contract with any precondition keeps
    the guard as well.
    """
    contracts = ctx.get("contracts") or []
    trusted = set()
    declared = set()
    for contract in contracts:
        if not isinstance(contract, dict):
            continue
        key = (str(contract.get("holder") or ""),
               str(contract.get("method") or ""))
        if str(contract.get("decided_by") or "").lower() in (
                "user", "human", "reviewed", "confirmed"):
            trusted.add(key)
        if any(isinstance(item, dict) and item.get("check")
               for item in contract.get("preconditions") or []):
            declared.add(key)
    pattern = re.compile(
        r"(?m)^(?P<indent>[ \t]*)if\s+\w+\.(?:status|state)\s*!=\s*"
        r"(['\"]).*?\2\s*:\s*\n"
        r"(?P=indent)[ \t]+raise\s+errors\.[A-Za-z_][A-Za-z0-9_]*[^\n]*\n")
    for filename in ("services.py", "repositories.py"):
        text = files.get(filename)
        if not isinstance(text, str):
            continue

        def repl(match):
            current_holder = None
            current_method = None
            for line in text[:match.start()].splitlines():
                stripped = line.strip()
                if stripped.startswith("class "):
                    current_holder = stripped[6:].split("(")[0].strip().rstrip(":")
                    current_method = None
                elif stripped.startswith("def ") and "(" in stripped:
                    current_method = stripped[4:].split("(")[0].strip()
            key = (current_holder, current_method)
            if key not in trusted or key in declared:
                return match.group(0)
            return ""

        updated = pattern.sub(repl, text)
        if updated != text:
            files[filename] = updated
    return files


def repair_related_primary_keys(files, ctx):
    """Use the related model's PK when a repository body says `self.PK`.

    An LLM body occasionally writes `self._store.get('Category', self.PK, ...)`
    while `self.PK` belongs to the current repository.  The model graph has the
    related primary key; substitute it rather than leaving a lookup that only
    works when both entities happen to use `id`.
    """
    text = files.get("repositories.py")
    if not isinstance(text, str):
        return files, []
    pattern = re.compile(
        r"self\._store\.get\((['\"])([A-Za-z_][A-Za-z0-9_]*)\1\s*,\s*self\.PK\s*,")
    repaired = []
    def replace(match):
        entity = match.group(2)
        primary = primary_key_of(ctx, entity)
        if not primary or normalize(primary) == "pk":
            return match.group(0)
        repaired.append(f"{entity}.{primary}")
        return f"self._store.get({match.group(1)}{entity}{match.group(1)}, {primary!r},"
    text = pattern.sub(replace, text)
    if repaired:
        files["repositories.py"] = text
    return files, repaired


def repair_service_dates(files):
    """Make generated service date parsing accept dates and ISO strings."""
    text = files.get("services.py")
    if not isinstance(text, str):
        return files
    marker = "__ESUS_AS_DATE_IMPL__"
    text = text.replace(
        "return datetime.date.fromisoformat(str(value))",
        f"return {marker}(str(value))")
    text = text.replace("datetime.date.fromisoformat(", "_as_date(")
    text = text.replace(f"{marker}(", "datetime.date.fromisoformat(")
    # A model body often slices a date field directly (`expense_date[:7]`)
    # after `_as_date` has already turned the CLI value into a date object.
    text = re.sub(
        r"(\b[A-Za-z_]\w*\.\w*(?:date|_at))\s*\[",
        lambda match: f"str({match.group(1)})[", text)
    # The same body may compare a string date to a date-typed parameter.
    text = re.sub(
        r"(\b\w+_date_str)\s*([<>]=?)\s*(start_date|end_date|from_date|to_date)\b",
        lambda match: (f"{match.group(1)} {match.group(2)} "
                       f"str({match.group(3)})[:10]"), text)
    files["services.py"] = text
    return files


def normalize_state_spellings(files, ctx):
    """Use the spelling the documents use for a state literal.

    Model-written bodies sometimes mix `canceled` and `cancelled` even when
    the error/invariant text chooses one. Only string literals are changed,
    and only when one spelling is present in the requirements/error/invariant
    text.
    """
    document_text = " ".join([
        str(ctx.get("requirements") or ""),
        " ".join(str(item.get("description") or "")
                 for item in ctx.get("errors") or [] if isinstance(item, dict)),
        " ".join(str(item.get("text") or "")
                 for item in ctx.get("invariants") or [] if isinstance(item, dict)),
    ]).lower()
    replacements = {}
    for variants in (("canceled", "cancelled"),
                     ("cancelation", "cancellation")):
        present = [variant for variant in variants
                   if re.search(rf"\b{re.escape(variant)}\b", document_text)]
        # Conflicting vocabularies are not resolved by picking one; leave the
        # text untouched for review instead of rewriting half the documents.
        if len(present) == 1:
            chosen = present[0]
            for variant in variants:
                if variant != chosen:
                    replacements[variant] = chosen
    if not replacements:
        return files
    for filename, text in list(files.items()):
        if not isinstance(text, str) or not filename.endswith(".py"):
            continue
        for old, new in replacements.items():
            text = text.replace(f'"{old}"', f'"{new}"')
            text = text.replace(f"'{old}'", f"'{new}'")
        files[filename] = text
    return files


def _clean_error_boundary(source):
    """Wrap the fallback's `main()` so expected failures are not tracebacks.

    A generated single-file tool often validates paths before its own `try`.
    The fallback has no domain architecture to preserve, so its command
    boundary is fixed here: exit status and wording stay the program's, but
    an uncaught exception becomes one concise stderr line.
    """
    guard = re.compile(
        r"(?ms)^if\s+__name__\s*==\s*['\"]__main__['\"]\s*:\s*\n"
        r"(?:[ \t]+.*(?:\n|$))*")
    replacement = (
        'if __name__ == "__main__":\n'
        "    try:\n"
        "        main()\n"
        "    except SystemExit:\n"
        "        raise\n"
        "    except Exception as error:\n"
        "        print(f\"error: {error}\", file=sys.stderr)\n"
        "        raise SystemExit(1)\n")
    if guard.search(source):
        return guard.sub(replacement, source, count=1)
    return source.rstrip() + "\n\n\n" + replacement
