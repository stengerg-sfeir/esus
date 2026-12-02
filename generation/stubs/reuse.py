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
from kernel.extraction.provenance import provenance_matches

from ..constants import (
    DEFAULT_STUB_CONTEXT, FALLBACK_SEED, FALLBACK_TEMPERATURE,
    GENERATED_DIR, HINT_SEED, HINT_TEMPERATURE, METHOD_REPAIRS_NAME,
    STORE_CONTRACT,
)
from . import config

from .config import STUB_FILES
from .parser import _add_imports, _stub_method, find_stub_spans


def load_method_repairs(output_dir, current_sha=None, current_architecture_sha=None):
    """Load repairs only when their prompt and architecture stamps match."""
    try:
        with open(os.path.join(output_dir, METHOD_REPAIRS_NAME),
                  encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {}
    current = {"requirements_sha": current_sha,
               "architecture_sha256": current_architecture_sha}
    if not provenance_matches(payload, current):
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
                found[(filename, cls, method)] = {
                    "docstring": docstring,
                    "body": body,
                    "signature": lines[index].strip(),
                }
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
    docstring, body = cached["docstring"], cached["body"]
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


def reuse_reviewed_bodies(files, previous, current_provenance=None):
    """Re-splice reviewed LLM bodies into the freshly emitted stubs.

    Returns `[(label, status, note)]`: `reused` only when the method
    signature, reviewed description, requirements hash, complete
    architecture hash and reviewed-contract hash match. Legacy bodies without both provenance stamps
    remain stubs. This is a preservation step, not generation: it never
    invents a body and never changes one that the current emitter made
    mechanical.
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
            fresh_doc = info.get("docstring") or ""
            old_doc = cached.get("docstring") or ""
            strip_tag = lambda value: re.sub(
                r"\s*\[[^\]]*\]", "", value).strip()
            tag = re.search(r"\[(llm-written by [^\]]*)\]", old_doc)
            stamp = tag.group(1) if tag else ""
            requirements_match = re.search(
                r"(?:^|; )requirements_sha=([0-9a-f]{64})(?:; |$)", stamp)
            architecture_match = re.search(
                r"(?:^|; )architecture_sha256=([0-9a-f]{64})(?:; |$)", stamp)
            review_match = re.search(
                r"(?:^|; )review_sha256=([0-9a-f]{64})(?:; |$)", stamp)
            current = current_provenance or {}
            provenance_ok = bool(
                requirements_match and architecture_match and review_match
                and current.get("requirements_sha")
                and current.get("architecture_sha256")
                and current.get("review_sha256")
                and requirements_match.group(1) == current["requirements_sha"]
                and architecture_match.group(1) == current["architecture_sha256"]
                and review_match.group(1) == current["review_sha256"])
            if (info.get("def") != cached.get("signature")
                    or strip_tag(fresh_doc) != strip_tag(old_doc)
                    or not provenance_ok):
                rows.append((label, "kept",
                             "the method signature, reviewed description, or extraction provenance changed or is missing"))
                continue
            candidate = _spliced_reviewed(text, _start, _end, info, cached)
            candidate, added = _add_imports(candidate, "\n".join(cached["body"]))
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

