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

from .fill import _spliced_candidate
from .parser import _return_annotation, _stub_method, find_stub_spans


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

