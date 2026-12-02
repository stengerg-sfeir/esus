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

from .config import BODY_FROM_IMPORTS, BODY_IMPORTS, _CODE_LINE, _FENCE_LINE, _PYTHON_TAGS
from .config import BODY_FROM_IMPORTS, BODY_IMPORTS, _CODE_LINE, _FENCE_LINE, _PYTHON_TAGS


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
    for name, module in BODY_FROM_IMPORTS.items():
        if not re.search(rf"\b{re.escape(name)}\b", body_text):
            continue
        if re.search(
                rf"^from\s+{re.escape(module)}\s+import\s+[^\n]*\b{re.escape(name)}\b",
                text, re.M):
            continue
        if re.search(rf"^(?:class|def)\s+{re.escape(name)}\b", text, re.M):
            continue
        lines = text.splitlines()
        anchor = max((index for index, line in enumerate(lines)
                      if re.match(r"^(?:import|from) \w", line)), default=0)
        lines.insert(anchor + 1, f"from {module} import {name}")
        text = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
        added.append(f"{module}.{name}")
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

