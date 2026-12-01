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

