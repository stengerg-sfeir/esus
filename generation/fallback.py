"""Degenerate-architecture fallback: one program from the requirements."""

import os
import sys

from kernel.consistency.loader import load_requirements
from kernel.extraction import runner
from kernel.extraction.server_backend import ServerError

from generation.constants import (
    FALLBACK_SEED, FALLBACK_TEMPERATURE, GENERATED_DIR,
)
from generation.stubs.fallback import fallback_prompt
from generation.stubs.parser import strip_code_fences
from generation.stubs import _clean_error_boundary
from generation.surface import load_context


def generate_fallback(out_dir, model_path):
    """Write `generated/app.py` from the requirements; return the exit code."""
    requirements = load_requirements(out_dir)
    if not requirements:
        print(f"error: {out_dir} has no requirements.txt to generate from")
        return 1
    ctx = load_context(out_dir)
    prompt = fallback_prompt(requirements, ctx["errors"])
    try:
        llm = runner.load_model(model_path, logits_all=False)
    except ServerError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    result = runner.generate_free(llm, prompt, "fallback",
                                  temperature=FALLBACK_TEMPERATURE,
                                  seed=FALLBACK_SEED)
    code = strip_code_fences(result.text)
    if not code:
        print("error: the model returned no code for the fallback program")
        return 1
    code = _clean_error_boundary(code)
    try:
        compile(code, "app.py", "exec")
    except SyntaxError as error:
        print(f"error: the fallback program does not parse ({error}) — "
              f"not writing it")
        return 1
    header = ('"""LLM-generated fallback: the extracted architecture is empty (no models,\n'
              'services or commands), so there is nothing mechanical to be faithful to.\n'
              f'Generated from {out_dir}/requirements.txt by `generator.py --model`; '
              'verify by running it.\n'
              '"""\n\n')
    target = os.path.join(out_dir, GENERATED_DIR)
    os.makedirs(target, exist_ok=True)
    path = os.path.join(target, "app.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(header + code + "\n")
    print(f"degenerate architecture (no models, services or commands) — LLM fallback")
    print(f"[write] {path} ({result.tokens} tokens in {result.seconds:.1f}s)")
    print(f"verify by running it: python3 {path}")
    return 0

