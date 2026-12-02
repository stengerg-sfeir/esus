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

from .config import STUB_FILES
from .checks import _add_collection_creates, _body_complaints, _body_refusal, _is_degenerate_answer, _normalise_create_return_usage, _normalise_repository_keywords, _normalise_repository_returns, _normalise_store_calls, _qualify_error_names
from .config import STUB_FILES
from .hints import _repair_hints
from .parser import _add_imports, _answer_continued, _class_names, _clean_body, _last_code_block, _method_signatures, _module_names, _stub_method, find_stub_spans
from .prompt import _api_reference, _exact_api_reference, _honest_api_reference, _requirements_line, _target_contract, stub_prompt


def _spliced_candidate(text, start, end, info, body, model_name, provenance=None):
    """The module with the stub's raise replaced by `body`, tag rewritten."""
    lines = text.splitlines()
    replacement = []
    docstring = info.get("docstring")
    if docstring:
        stamp = ""
        if (isinstance(provenance, dict)
                and provenance.get("requirements_sha")
                and provenance.get("architecture_sha256")
                and provenance.get("review_sha256")):
            stamp = (
                f"; requirements_sha={provenance['requirements_sha']}"
                f"; architecture_sha256={provenance['architecture_sha256']}"
                f"; review_sha256={provenance['review_sha256']}")
        replacement.append(re.sub(
            r"\[[^\]]*\]\s*(\"\"\")$",
            lambda match: f"[llm-written by {model_name} — review{stamp}]"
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


DEGENERATE_RETRY_PENALTY = 1.1
DEGENERATE_RETRY_LAST_N = 256


def _answered(framing, llm, prompt, label, temperature=FALLBACK_TEMPERATURE,
              seed=FALLBACK_SEED, max_new_tokens=config.BODY_MAX_NEW_TOKENS,
              repeat_penalty=None, repeat_last_n=None):
    """One body generation with a small fixed budget.

    A body is not a document: 1,024 tokens is already generous. A truncated
    body is not retried with the whole context; the stub stays visible, so a
    looping model cannot turn one bad ask into thousands of discarded tokens.
    `temperature` and `seed` default to the deterministic settings; the hint
    ask raises the temperature to break an exact repetition. Repetition
    penalties are passed only by the targeted degenerate retry.
    """
    extra = {}
    if repeat_penalty is not None:
        extra["repeat_penalty"] = repeat_penalty
    if repeat_last_n is not None:
        extra["repeat_last_n"] = repeat_last_n
    return framing(llm, prompt, label, temperature=temperature,
                   seed=seed, max_new_tokens=max_new_tokens, **extra)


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


def fill_stubs(files, model_path, requirements, out=print, dump_path=None,
               context=DEFAULT_STUB_CONTEXT, contracts=None, repairs_by_method=None,
               provenance=None):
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
                candidate = _spliced_candidate(
                    text, start, end, info, body, model_name, provenance)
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
                if _is_degenerate_answer(result.text):
                    # One targeted retry: a repetition penalty only where the
                    # detector fired, never on ordinary code.
                    retry = _answered(
                        framing, llm, prompt,
                        f"stub:{label}:degenerate-retry",
                        seed=FALLBACK_SEED + 1,
                        repeat_penalty=DEGENERATE_RETRY_PENALTY,
                        repeat_last_n=DEGENERATE_RETRY_LAST_N,
                    )
                    if not _is_degenerate_answer(retry.text):
                        result = retry
            except Exception as error:  # one failed call keeps one stub
                note = f"the model failed ({error})"
                rows.append((label, "kept", note))
                dumped.append({"label": label, "status": "kept",
                               "note": note, "answer": None})
                continue
            if _is_degenerate_answer(result.text):
                # The model filled the budget with one token or line. Keeping
                # the stub is the only safe outcome; a longer retry would just
                # give the loop more room.
                note = "the answer degenerated into a repetition"
                rows.append((label, "kept", note))
                dumped.append({"label": label, "status": "kept", "note": note,
                               "answer": result.text,
                               **_attempt_fields(result)})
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

