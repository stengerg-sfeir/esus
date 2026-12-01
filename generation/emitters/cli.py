"""CLI emitter: argparse and click surfaces over the adapters."""

import pprint
import re

from kernel import codegen
from kernel.consistency.checks_surface import COMMAND_VERB_STEMS
from kernel.consistency.naming import normalize

from generation.constants import STORE_CONTRACT
from generation.context import fields_of


def _option_plans(options, stats):
    """Emitted `{flags, dest, type, ...}` per declared option.

    One planning pass so the parser lines and the binding choices read the
    same skips: help/version are argparse's, a repeated dest registers once,
    a flag string taken twice on one parser keeps its free strings or is
    skipped with none left — reported either way, since one flag goes
    unreachable.
    """
    plans = []
    seen = set()
    taken = {"-h", "--help"}
    for option in options or []:
        if not isinstance(option, dict):
            continue
        raw = (option.get("name") or option.get("short") or "").strip()
        if not raw.startswith("-"):
            raw = "--" + raw if raw else ""
        # A multi-character single-dash token is a long option written with
        # the wrong arity (`-title`), not a short flag. Emit the standard
        # spelling the requirements use (`--title`); a true short flag such
        # as `-t` is left alone.
        if raw.startswith("-") and not raw.startswith("--") \
                and len(raw) > 2:
            raw = "--" + raw[1:]
        if not raw:
            continue
        if raw.lstrip("-").lower() in ("help", "version"):
            stats.setdefault("skipped_options", []).append(raw)
            continue
        dest = codegen.sanitize(raw.lstrip("-").replace("-", "_"), "opt")
        if dest in seen:
            continue
        seen.add(dest)
        flags = [raw]
        short = (option.get("short") or "").strip()
        if short and short != raw:
            flags.append(short)
        flags = [f for f in flags if f not in taken]
        if not flags:
            stats.setdefault("skipped_options", []).append(f"{raw} (all flag strings taken)")
            continue
        taken.update(flags)
        plans.append({"flags": flags, "dest": dest,
                      "otype": (option.get("type") or "str").strip().lower(),
                      "required": bool(option.get("required")),
                      "default": option.get("default")})
    return plans


def _render_plan(indent, parser_var, plan):
    """The `add_argument` line for one planned option."""
    parts = [f"{flag!r}" for flag in plan["flags"]]
    otype = plan["otype"]
    if otype == "bool":
        parts.append("action='store_true'" if not plan["default"] else "action='store_false'")
        if plan["default"]:
            parts.append("default=True")
    elif otype == "list":
        parts.append("nargs='*'")
        if plan["default"] is not None:
            parts.append(f"default={plan['default']!r}")
    else:
        parts.append(f"type={ {'str': 'str', 'int': 'int', 'float': 'float'}.get(otype, 'str')}")
        parts.append(f"required={plan['required']!r}")
        if plan["default"] is not None:
            parts.append(f"default={plan['default']!r}")
    parts.append(f"dest={plan['dest']!r}")
    return f"{indent}{parser_var}.add_argument({', '.join(parts)})"


def _emit_options(indent, parser_var, options, stats, destinations=None):
    """`add_argument` lines; emitted `(dest, flag, kind)` pairs are collected
    into `destinations` for the binding choices and dead-option check."""
    lines = []
    for plan in _option_plans(options, stats):
        lines.append(_render_plan(indent, parser_var, plan))
        if destinations is not None:
            destinations.append(
                (plan["dest"], plan["flags"][0],
                 "truthy" if plan["otype"] == "bool" else "value"))
    return lines


def _service_method(ctx, service_ref, method_name):
    """The documented method object for a service/repo reference, or None."""
    wanted = normalize(service_ref or "")
    for repo in ctx["repositories"]:
        names = {normalize(repo.get("interface_name") or ""),
                 normalize(repo.get("entity") or "")}
        if wanted not in names:
            continue
        for method in repo.get("methods") or []:
            if isinstance(method, dict) and method.get("name") == method_name:
                return method
    for service in ctx["services"]:
        if normalize(service.get("service_name") or "") != wanted:
            continue
        for method in service.get("methods") or []:
            if isinstance(method, dict) and method.get("name") == method_name:
                return method
    return None


def _return_shape(ctx, returns):
    """`collection`, `entity` or `scalar` — how a method's result displays."""
    if not isinstance(returns, str):
        return "scalar"
    words = {normalize(token) for token in
             re.findall(r"[A-Za-z_][A-Za-z0-9_]*", returns)}
    if "list" in words:
        return "collection"
    names = {normalize(name) for name in ctx["entity_names"]
             if isinstance(name, str)}
    return "entity" if words & names else "scalar"


def _alternate_actions(ctx, base_action, dests, actions):
    """Adapter actions this leaf's flags feed end-to-end, sorted.

    Only a leaf whose bound method takes no arguments can be refined by its
    flags — `budget list` reading everything becomes the category-month
    read when both flags are passed. A method that already takes arguments
    (`remove_product(id)`, `get_product(id)`) is not an unfiltered fallback,
    and its flags must never redirect it to a different action.

    An alternate counts only when every declared field binds to one of the
    leaf's own flags AND the same names are actual parameters of the
    action's target method, whose result still displays like a list. The
    parameter check is what refuses a mis-targeted document: the action
    `list_books_by_author` points at the availability filter with an
    `author_id` field, and no wiring may paper over that contradiction.
    """
    base = actions.get(base_action) or {}
    service = base.get("target_service")
    base_method = _service_method(ctx, service, base.get("target_method"))
    if base_method is None or base_method.get("params"):
        return []
    alternates = []
    for name in sorted(actions):
        spec = actions.get(name)
        if not isinstance(spec, dict) or name == base_action:
            continue
        if spec.get("target_service") != service:
            continue
        fields = [f for f in spec.get("input_fields") or []
                  if isinstance(f, dict) and f.get("field_name")]
        if not fields:
            continue
        method = _service_method(ctx, service, spec.get("target_method"))
        if method is None:
            continue
        params = {p.get("name") for p in method.get("params") or []
                  if isinstance(p, dict) and isinstance(p.get("name"), str)}
        if not all(f["field_name"] in params for f in fields):
            continue
        if _return_shape(ctx, method.get("return_type")) not in ("collection",
                                                                 "entity"):
            continue
        bindings = []
        used = set()
        ok = True
        for field in fields:
            source = field.get("flag") or field["field_name"]
            dest = codegen.bind_field(dests, source)
            if dest is None or dest in used:
                ok = False
                break
            used.add(dest)
            bindings.append((field["field_name"], dest))
        if not ok:
            continue
        alternates.append((name, bindings))
    return alternates


def _route_field(record, method):
    """The adapter field that carries a routed flag into the method.

    A parameterless route has none (the flag is a switch). A value route
    names the method's single parameter and the transform its CLI type
    needs; the record was checked against the signature by the review.
    """
    target = record.get("target_param")
    if not isinstance(target, str) or not target:
        return None
    params = [p for p in (method or {}).get("params") or []
              if isinstance(p, dict)]
    if len(params) != 1:
        return None
    if normalize(params[0].get("name") or "") != normalize(target):
        return None
    return {"field_name": params[0].get("name"), "target_param": target,
            "transform": record.get("transform") or "DIRECT",
            "required": True}


def _route_action_key(actions, service, method, field=None, dest=None):
    """An action key for a recorded route, synthesized when none exists.

    A parameterless routed method usually has no adapter action (that is why
    the flag is stranded); the virtual entry calls it with no arguments. A
    value route always gets its own action: reusing an adapter that maps the
    same method to different flags would send the value to the wrong dest.
    """
    if field is None:
        for name, spec in actions.items():
            if (isinstance(spec, dict)
                    and spec.get("target_service") == service
                    and spec.get("target_method") == method
                    and not (spec.get("input_fields") or [])):
                return name
        key = codegen.sanitize(method, "route")
        while key in actions:
            key += "_route"
        actions[key] = {"action_name": key, "target_service": service,
                        "target_method": method, "input_fields": []}
        return key
    key = codegen.sanitize(f"{method}_{dest or field['field_name']}", "route")
    while key in actions:
        key += "_route"
    actions[key] = {"action_name": key, "target_service": service,
                    "target_method": method, "input_fields": [field]}
    return key


def _leaf_choices(ctx, where, destinations, base_bound, actions, usage):
    """`[(action, score, need)]`: routes, mechanical alternates, fallback.

    `need` items are `(dest, kind, flag)` — `kind` `truthy` for boolean
    selectors, `value` for valued flags. The recorded routes come first
    (explicit human decisions), then alternates (document-derived), and
    the bound action last with an empty need, so dispatch always has a
    fallback and flags win over it whenever they are passed.
    """
    command, subcommand = where
    base_action, base_score = base_bound
    flag_of = {dest: flag for dest, flag, _kind in destinations}
    kind_of = {dest: kind for dest, _flag, kind in destinations}
    choices = []
    for record in ctx.get("routes") or []:
        if (record.get("command"), record.get("subcommand")) != where:
            continue
        flag = record.get("flag")
        if flag not in flag_of:
            continue
        service = record.get("service")
        method = record.get("method")
        method_spec = _service_method(ctx, service, method)
        if method_spec is None:
            continue
        field = _route_field(record, method_spec)
        if record.get("target_param") and field is None:
            continue
        if field is not None and kind_of[flag] != "value":
            # The component was not retyped: a boolean switch cannot carry
            # an author_id. Refuse rather than call the method with True.
            continue
        key = _route_action_key(actions, service, method, field, flag)
        if field is not None:
            usage.setdefault(key, []).append((field["field_name"], flag))
        choices.append((key, base_score,
                        ((flag, kind_of[flag], flag_of[flag]),)))
    used = [dest for dest, _flag, _kind in destinations]
    for name, bindings in _alternate_actions(ctx, base_action, used, actions):
        usage.setdefault(name, []).extend(bindings)
        need = tuple((dest, kind_of[dest], flag_of[dest])
                     for _field, dest in bindings)
        choices.append((name, base_score, need))
    choices.append((base_action, base_score, ()))
    return choices


def _report_dead_options(where, dead, stats):
    """Declared options no choice reads: parsed, then ignored.

    `member list -active-only` printed every member — the flag parsed and
    did nothing, which is worse than refusing. The surface is the
    documents'; removing or wiring the flag is a human decision, so it is
    reported here, never silently dropped and never guessed at.
    """
    for _dest, flag, _kind in dead:
        stats.setdefault("dead_options", []).append(
            f"{where}: {flag} — no adapter field reads it")


def _leaf_scan(ctx, bindings, stats):
    """Plan every leaf once: flags, choices, and flags no choice reads.

    Shared by the emitter and the route review (`review_surface.py`): the
    same numbers decide what the CLI dispatches to and what the review asks
    about. Returns `(leaves, actions, argv, targets, assembled)`; each leaf
    carries `plans`, `destinations`, `choices` and `dead`.
    """
    actions = {a["action_name"]: a for a in ctx["adapters"]}
    invocation = (ctx["components"].get("facade") or {}).get("invocation") or {}
    argv = codegen.action_argv(ctx["adapters"], bindings, invocation)
    targets = codegen.action_targets(ctx["adapters"], ctx["services"],
                                     ctx["repositories"], ctx["entity_names"])
    assembled = {}
    for name, adapter in actions.items():
        assembled[name] = [
            f["field_name"] for f in adapter.get("input_fields") or []
            if isinstance(f, dict) and f.get("field_name")
            and codegen.is_assembly_field(adapter, f["field_name"],
                                          targets.get(name, {}))]
    # The choices phase: plan every leaf's flags once, work out what each
    # leaf may dispatch to, and only then let the emitter write the file in
    # its final order.
    leaves = []
    usage = {}
    for command in invocation.get("commands") or []:
        if not isinstance(command, dict) or not command.get("name"):
            continue
        cname = command["name"]
        subs = [s for s in (command.get("subcommands") or [])
                if isinstance(s, dict) and s.get("name")]
        if not subs:
            leaf_names = [None]
        else:
            # A recognized action group may also expose its own leaf (for
            # example `return --loan-id`) beside nested commands. The binding
            # phase adds that parent key only when the group has an action.
            leaf_names = ([None] if bindings.get((cname, None)) is not None else [])
            leaf_names.extend(s["name"] for s in subs)
        for sname in leaf_names:
            plans = _option_plans(codegen.leaf_options(invocation, cname, sname),
                                  stats)
            destinations = [(plan["dest"], plan["flags"][0],
                             "truthy" if plan["otype"] == "bool" else "value")
                            for plan in plans]
            bound = bindings.get((cname, sname))
            choices = None
            consumed = set()
            if bound:
                choices = _leaf_choices(ctx, (cname, sname), destinations,
                                        bound, actions, usage)
                for _action, _score, need in choices:
                    consumed.update(dest for dest, _kind, _flag in need)
                base_action = bound[0]
                for field in (actions.get(base_action) or {}).get("input_fields") or []:
                    if not isinstance(field, dict) or not field.get("field_name"):
                        continue
                    if field["field_name"] in assembled.get(base_action, []):
                        continue
                    dest = argv.get(base_action, {}).get(field["field_name"])
                    if dest:
                        consumed.add(dest)
            leaves.append({"command": cname, "subcommand": sname,
                           "plans": plans, "destinations": destinations,
                           "choices": choices,
                           "dead": [item for item in destinations
                                    if item[0] not in consumed] if bound else []})
    # Alternate choices read flags through argv: fill in their field→dest
    # mapping from the leaves that select them (the action itself was never
    # bound, so action_argv could not know these).
    for action, pairs in usage.items():
        entry = argv.setdefault(action, {})
        for field, dest in pairs:
            if entry.get(field) is None:
                entry[field] = dest
    # Routes may have synthesized actions after the first target pass.
    targets = codegen.action_targets(list(actions.values()), ctx["services"],
                                     ctx["repositories"], ctx["entity_names"])
    return leaves, actions, argv, targets, assembled


def _click_commands(invocation, leaves):
    """A declarative command tree for the click backend.

    Keeping the tree as data makes the generated module small: one generic
    `_make_command` turns plans into `click.Option`s, and click owns parsing,
    help, typing and exit codes.
    """
    leaf_index = {(leaf["command"], leaf["subcommand"]): leaf
                  for leaf in leaves}
    tree = {}
    for command in invocation.get("commands") or []:
        if not isinstance(command, dict) or not command.get("name"):
            continue
        cname = command["name"]
        subs = [sub for sub in (command.get("subcommands") or [])
                if isinstance(sub, dict) and sub.get("name")]
        if not subs:
            leaf = leaf_index.get((cname, None)) or {}
            tree[cname] = {"binding": (cname, None),
                           "plans": leaf.get("plans") or []}
            continue
        children = {}
        for sub in subs:
            sname = sub["name"]
            leaf = leaf_index.get((cname, sname)) or {}
            node = {"binding": (cname, sname), "plans": leaf.get("plans") or []}
            words = sname.split()
            if len(words) <= 1:
                children[sname] = node
                continue
            # A path (`category add`) becomes nested groups: `category` holds
            # `add`. The binding keeps the whole path, so dispatch still finds
            # the leaf by (command, path).
            holder = children
            for word in words[:-1]:
                holder = holder.setdefault(word, {}).setdefault("subcommands", {})
            holder.setdefault(words[-1], {}).update(node)
        group = {"subcommands": children}
        parent = leaf_index.get((cname, None))
        if parent is not None:
            group["binding"] = (cname, None)
            group["plans"] = parent.get("plans") or []
        tree[cname] = group
    return tree


def _click_cli_tail(leaves, invocation, stats):
    """The click-specific half of `cli.py`; shares ADAPTERS/BINDINGS/helpers."""
    commands = _click_commands(invocation, leaves)
    lines = ["", "",
             "COMMANDS = " + pprint.pformat(commands, width=110,
                                             sort_dicts=False),
             "",
             "",
             "def _make_option(plan):",
             "    attrs = {}",
             "    otype = plan.get('otype')",
             "    if otype == 'bool':",
             "        attrs['is_flag'] = True",
             "        attrs['default'] = bool(plan.get('default'))",
             "    elif otype == 'list':",
             "        attrs['multiple'] = True",
             "        attrs['type'] = str",
             "    else:",
             "        attrs['type'] = {'str': str, 'int': int,",
             "                         'float': float}.get(otype, str)",
             "        attrs['required'] = bool(plan.get('required'))",
             "        if plan.get('default') is not None:",
             "            attrs['default'] = plan['default']",
             "    return click.Option(list(plan['flags']) + [plan['dest']], **attrs)",
             "",
             "",
             "def _make_command(name, spec):",
             "    if 'subcommands' in spec:",
             "        params = [_make_option(dict(plan, required=False))",
             "                  for plan in spec.get('plans', [])]",
             "        callback = None",
             "        if 'binding' in spec:",
             "            def callback(ctx, **kwargs):",
             "                if ctx.invoked_subcommand is None:",
             "                    return _dispatch(spec['binding'], kwargs, ctx.obj)",
             "            callback = click.pass_context(callback)",
             "        group = click.Group(name, params=params, callback=callback,",
             "                            invoke_without_command=('binding' in spec))",
             "        for child_name, child in spec['subcommands'].items():",
             "            group.add_command(_make_command(child_name, child))",
             "        return group",
             "    def callback(deps, **kwargs):",
             "        return _dispatch(spec['binding'], kwargs, deps)",
             "    params = [_make_option(plan) for plan in spec.get('plans', [])]",
             "    return click.Command(name, params=params,",
             "                         callback=click.pass_obj(callback))",
             "",
             "",
             "def _call(bound, values, deps):",
             "    action = bound[0]",
             "    spec = ADAPTERS[action]",
             "    service = deps['services'][_sanitize(spec['service'])]",
             "    method = getattr(service, _sanitize(spec['method']))",
             "    present = {_normalize(k): v for k, v in values.items()}",
             "    argv = spec.get('argv', {})",
             "    targets = spec.get('targets', {})",
             "    assembled = set(spec.get('assembled', []))",
             "    grouped = {}",
             "    for field_name, (target_param, kind, required) in spec['fields']:",
             "        if field_name in assembled:",
             "            continue  # built from its sibling fields, not from argv",
             "        dest = argv.get(field_name)",
             "        given = present.get(_normalize(dest)) if dest is not None else None",
             "        # An absent no-value flag parses as False: it was not given, so the",
             "        # method's own default applies (`member list` without --active-only",
             "        # lists everyone, not the inactive).",
             "        if given is None or given is False:",
             "            if required and given is None:",
             "                raise ValueError(f\"missing required field {field_name!r} for {action!r}\")",
             "            if given is None and spec.get('creates') and str(field_name).endswith('date') and str(field_name) not in ('due_date', 'return_date', 'start_date', 'end_date', 'birth_date'):",
             "                given = datetime.date.today()",
             "            else:",
             "                continue",
             "        value = _transform(kind, given, field_name)",
             "        if targets.get(target_param) and targets[target_param].startswith('__mapping__:'):",
             "            grouped.setdefault(target_param, {})[field_name] = value",
             "        elif targets.get(target_param) is not None:",
             "            grouped.setdefault(target_param, {})[field_name] = value",
             "        else:",
             "            grouped[target_param] = value",
             "    call_kwargs = {}",
             "    for target_param, value in grouped.items():",
             "        model_name = targets.get(target_param)",
             "        if model_name and model_name.startswith('__mapping__:'):",
             "            call_kwargs[_sanitize(target_param)] = value",
             "        elif model_name is not None and isinstance(value, dict):",
             "            call_kwargs[_sanitize(target_param)] = getattr(models, model_name)(**value)",
             "        else:",
             "            call_kwargs[_sanitize(target_param)] = value",
             "    return method(**call_kwargs)",
             "",
             "",
             "def _sanitize(text):",
             '    cleaned = "".join(c if c.isalnum() or c == "_" else "_" for c in str(text))',
             '    cleaned = cleaned.strip("_") or "opt"',
             '    return "_" + cleaned if cleaned[:1].isdigit() else cleaned',
             "",
             "",
             "def build_cli(db_path=None):",
             "    store = Store(db_path, SCHEMA)",
             "    repos = {cls_name: getattr(repositories, cls_name)(store) for cls_name in REPOSITORIES}",
             "    hired = {cls_name: getattr(services, cls_name)(repos) for cls_name in SERVICES}",
             "    entities = {_normalize(name): getattr(models, name) for name in MODELS}",
             "    return {'store': store, 'repos': repos,",
             "            'services': {**repos, **hired},",
             "            'entities': entities}",
             "",
             "",
             "def _dispatch(binding, values, deps):",
             "    \"\"\"Run one click command against shared dependencies.\"\"\"",
             "    bound = BINDINGS.get(tuple(binding))",
             "    if bound is None:",
             "        raise click.ClickException(",
             "            f\"no adapter bound for {' '.join(binding)} — not implemented\")",
             "    choice, present = _choose(bound, values)",
             "    trouble = _incomplete(choice, bound, present)",
             "    if trouble:",
             "        raise click.ClickException(",
             "            f\"{' '.join(binding)}: {trouble}\")",
             "    try:",
             "        _show(_call(choice, values, deps))",
             "    except click.ClickException:",
             "        raise",
             "    except Exception as error:",
             "        raise click.ClickException(_error_text(error)) from error",
             "    return 0",
             "",
             "",
             "@click.group(" + repr(stats["prog"]) + ")",
             "@click.option('--db', default=None,",
             "              help=('SQLite file for record storage (default: ' + DEFAULT_DB + ' in the working directory; use :memory: to stay in memory)'))",
             "@click.pass_context",
             "def cli(ctx, db):",
             "    deps = build_cli(db or DEFAULT_DB)",
             "    ctx.obj = deps",
             "    ctx.call_on_close(lambda: deps['store'].close())",
             "",
             "",
             "for _name, _spec in COMMANDS.items():",
             "    cli.add_command(_make_command(_name, _spec))",
             "",
             "",
             "def main(argv=None):",
             "    try:",
             "        cli.main(args=argv, prog_name=" + repr(stats["prog"]) + ",",
             "                 standalone_mode=False)",
             "    except click.exceptions.Exit as error:",
             "        return error.exit_code",
             "    except click.ClickException as error:",
             "        error.show()",
             "        return error.exit_code",
             "    except click.Abort:",
             "        click.echo('Aborted!', err=True)",
             "        return 1",
             "    return 0",
             "",
             "",
             'if __name__ == "__main__":',
             "    sys.exit(main())",
             ""]
    return lines


def emit_cli(ctx, bindings, stats):
    """A CLI in the declared backend: every verb parses; bound verbs dispatch.

    A leaf may bind several choices: recorded routes (a flag selecting a
    method the documents never linked it to), mechanical alternates (an
    adapter action every one of whose fields the leaf's flags supply, and
    whose own target method agrees with those field names), then the plain
    bound action as the fallback. The first choice whose flags are all
    passed wins; flags that select nothing are reported, not ignored.
    """
    technology = ((ctx.get("components") or {}).get("facade") or {}).get("technology")
    click_backend = str(technology or "").strip().lower() == "click"
    repo_classes = [codegen.sanitize(r.get("interface_name") or r.get("entity"), "Repository")
                    for r in ctx["repositories"]]
    port_names = {normalize(r.get("interface_name") or "") for r in ctx["repositories"]}
    service_classes = [codegen.sanitize(s["service_name"], "Service")
                       for s in ctx["services"]
                       if normalize(s["service_name"]) not in port_names
                       and not normalize(s["service_name"]).endswith("repository")]
    model_names = [codegen.sanitize(m["name"], "Model") for m in ctx["models"]]
    leaves, actions, argv, targets, assembled = _leaf_scan(ctx, bindings, stats)
    for leaf in leaves:
        where = (leaf["command"] if leaf["subcommand"] is None
                 else f"{leaf['command']} {leaf['subcommand']}")
        _report_dead_options(where, leaf["dead"], stats)
        for action, _score, need in leaf["choices"] or []:
            if not need:
                continue
            stats.setdefault("choice_routes", []).append(
                f"{where}: "
                f"{' '.join(flag for _dest, _kind, flag in need)} -> {action}")
    lines = ['"""Command line. Every declared verb parses; bound verbs dispatch to',
             "their adapter's service method, unbound ones fail with the reason.",
             "",
             "Transforms follow the adapter document: DIRECT passes through, ISO_DATE",
             "validates ISO format, DECIMAL_TO_CENTS converts money to integer cents,",
             "CSV_LIST splits on commas, INT_LIST converts a list to integers,",
             "LOOKUP_ID coerces to int (existence is enforced by the repository's",
             "foreign-key check on write, or by the record lookup itself on read),",
             "BOOL_TO_ONE turns a selector such as --available-only into the",
             "minimum count of one.",
             '"""',
             "",
             "import click" if click_backend else "import argparse",
             "import dataclasses",
             "import datetime",
             "import json",
             "import sys",
             "",
             "import models",
             "import errors",
             "from schema import SCHEMA",
             "from store import Store",
             "import repositories",
             "import services",
             "",
             "",
             "MODELS = " + repr(model_names),
             "REPOSITORIES = " + repr(repo_classes),
             "SERVICES = " + repr(service_classes),
             "",
             "",
             "def _transform(kind, value, field):",
             '    if kind == "DIRECT" or value is None:',
             "        return value",
             '    if kind == "ISO_DATE":',
             "        text = str(value)",
             '        if "T" in text or " " in text:',
             "            return datetime.datetime.fromisoformat(text)",
             "        return datetime.date.fromisoformat(text)",
             '    if kind == "DECIMAL_TO_CENTS":',
             "        return int(round(float(value) * 100))",
             '    if kind == "CSV_LIST":',
              "        items = value if isinstance(value, (list, tuple)) else [value]",
              "        split = []",
              "        for part in items:",
              "            split.extend(p.strip() for p in str(part).split(\",\") if p.strip())",
              "        return split",
             '    if kind == "INT_LIST":',
              "        items = value if isinstance(value, (list, tuple)) else [value]",
              "        return [int(item) for item in items]",
             '    if kind == "LOOKUP_ID":',
             "        return int(value)",
             '    if kind == "ENUM_LOOKUP":',
             "        return str(value)",
             '    if kind == "BOOL_TO_ONE":',
             "        return 1 if value else 0",
             '    raise ValueError(f"unknown transform {kind!r} for {field!r}")',
             "",
             "",
             "def _show(result):",
             "    if result is None:",
             "        return",
             "    if isinstance(result, list):",
             "        for item in result:",
             "            _show(item)",
             "        return",
             "    if dataclasses.is_dataclass(result):",
             "        print(json.dumps(dataclasses.asdict(result), default=str))",
             "        return",
             "    if isinstance(result, (dict, tuple)):",
             "        print(json.dumps(result, default=str))",
             "        return",
             "    print(result)",
             "",
             "",
             "ADAPTERS = {"]
    for name in sorted(actions):
        adapter = actions[name]
        lines.append(f"    {name!r}: {{")
        lines.append(f"        'service': {adapter.get('target_service')!r},")
        lines.append(f"        'method': {adapter.get('target_method')!r},")
        lines.append("        'fields': [")
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict):
                continue
            lines.append(
                f"            ({field.get('field_name')!r}, "
                f"({field.get('target_param')!r}, {field.get('transform')!r}, "
                f"{bool(field.get('required'))!r})),")
        lines.append("        ],")
        lines.append(f"        'argv': {argv.get(name, {})!r},")
        lines.append(f"        'targets': {targets.get(name, {})!r},")
        lines.append(f"        'assembled': {assembled.get(name, [])!r},")
        creates = str(adapter.get("target_method") or "").lower().startswith(
            ("add", "create"))
        lines.append(f"        'creates': {creates!r},")
        lines.append("    },")
        for field in adapter.get("input_fields") or []:
            if not isinstance(field, dict) or not field.get("field_name"):
                continue
            if argv.get(name, {}).get(field["field_name"]) is None:
                stats.setdefault("unbound_fields", []).append(
                    f"{name}.{field['field_name']} (required={bool(field.get('required'))})")
    lines.append("}")
    choice_index = {(leaf["command"], leaf["subcommand"]): leaf["choices"]
                    for leaf in leaves}
    lines += ["", "", "BINDINGS = {  # (command, subcommand) -> [(action, score, need)]"]
    for (command, sub), bound in sorted(bindings.items(), key=lambda item: str(item[0])):
        if bound is None:
            lines.append(f"    {(command, sub)!r}: None,")
            stats["unmapped"].append(f"{command} {sub}" if sub else f"{command}")
        else:
            choices = choice_index.get((command, sub)) or [(bound[0], bound[1], ())]
            rendered = ", ".join(f"({action!r}, {score}, {need!r})"
                                 for action, score, need in choices)
            lines.append(f"    {(command, sub)!r}: [{rendered}],")
    lines.append("}")
    lines += ["", "",
              "def _normalize(text):",
              '    return "".join(c for c in str(text).lower() if c.isalnum())',
              "",
              "",
              "def _needs_met(present, need):",
              "    for dest, kind, _flag in need:",
              "        value = present.get(_normalize(dest))",
              "        if kind == 'truthy':",
              "            if not value:",
              "                return False",
              "        elif value is None:",
              "            return False",
              "    return True",
              "",
              "",
              "def _choose(bound, values):",
              "    \"\"\"The first choice whose flags are all passed: routes and",
              "    filters before the fallback, which needs nothing.\"\"\"",
              "    present = {_normalize(k): v for k, v in values.items()}",
              "    for choice in bound:",
              "        if _needs_met(present, choice[2]):",
              "            return choice, present",
              "    return bound[-1], present",
              "",
              "",
              "def _incomplete(chosen, bound, present):",
              "    \"\"\"Flags passed that select a choice also needing companions",
              "    (`--category` without `--month`): naming the missing flag beats",
              "    ignoring the one passed.\"\"\"",
              "    consumed = {dest for dest, _kind, _flag in chosen[2]}",
              "    for action, _score, need in bound:",
              "        if action == chosen[0]:",
              "            continue",
              "        passed = [item for item in need if _needs_met(present, (item,))]",
              "        if not passed or len(passed) == len(need):",
              "            continue",
              "        if any(item[0] in consumed for item in passed):",
              "            continue",
              "        missing = ' and '.join(item[2] for item in need",
              "                               if item not in passed)",
              "        return f'{action!r} also needs {missing}'",
              "    return None",
              "",
              "",
              "def _error_text(error):",
              "    \"\"\"A domain error keeps its class name when it carries no text.\"\"\"",
              "    detail = str(error)",
              "    name = type(error).__name__",
              "    return f'{name}: {detail}' if detail else name",
              "",
              "",
              f"DEFAULT_DB = {stats['prog'] + '.db'!r}",
              ""]
    invocation = (ctx["components"].get("facade") or {}).get("invocation") or {}
    if click_backend:
        lines += _click_cli_tail(leaves, invocation, stats)
        return "\n".join(lines) + "\n"
    lines += ["",
              "def build_parser():",
              f"    parser = argparse.ArgumentParser(prog={stats['prog']!r})",
              "    parser.add_argument('--db', default=None,",
              "                        help=('SQLite file for record storage "
              "(default: ' + DEFAULT_DB + ' in the working directory; "
              "use :memory: to stay in memory)'))",
              "    sub = parser.add_subparsers(dest='command')"]
    leaf_index = {(leaf["command"], leaf["subcommand"]): leaf
                  for leaf in leaves}
    for command in invocation.get("commands") or []:
        if not isinstance(command, dict) or not command.get("name"):
            continue
        cname = command["name"]
        cvar = codegen.sanitize(cname, "cmd")
        subs = [s for s in (command.get("subcommands") or [])
                if isinstance(s, dict) and s.get("name")]
        if not subs:
            lines.append(f"    p_{cvar} = sub.add_parser({cname!r})")
            for plan in (leaf_index.get((cname, None)) or {}).get("plans", []):
                lines.append(_render_plan("    ", f"p_{cvar}", plan))
            lines.append("    p_" + cvar + ".set_defaults(_binding=" + repr((cname, None)) + ")")
        else:
            lines.append(f"    p_{cvar} = sub.add_parser({cname!r})")
            parent_leaf = leaf_index.get((cname, None))
            if parent_leaf is not None:
                # Parent options must be optional while parsing a child path;
                # the adapter completeness check enforces them only when the
                # parent action itself runs.
                for plan in parent_leaf.get("plans", []):
                    group_plan = dict(plan, required=False)
                    lines.append(_render_plan("    ", f"p_{cvar}", group_plan))
                lines.append("    p_" + cvar + ".set_defaults(_parent_binding=" + repr((cname, None)) + ")")
            lines.append(f"    sub_{cvar} = p_{cvar}.add_subparsers(dest='subcommand')")
            groups = {(): f"sub_{cvar}"}
            for item in subs:
                sname = item["name"]
                svar = codegen.sanitize(sname, "sub")
                words = sname.split()
                holder = ()
                # A path (`category add`) is a chain of parsers: `category`
                # holds `add`. Each level stores its chosen name in the same
                # `subcommand` slot, which dispatch already ignores.
                for word in words[:-1] if len(words) > 1 else []:
                    key = holder + (word,)
                    if key not in groups:
                        gvar = codegen.sanitize("_".join(key), "grp")
                        lines.append(f"    p_{cvar}_{gvar} = {groups[holder]}.add_parser({word!r})")
                        lines.append(f"    sub_{cvar}_{gvar} = p_{cvar}_{gvar}.add_subparsers(dest='subcommand')")
                        groups[key] = f"sub_{cvar}_{gvar}"
                    holder = key
                leaf_name = words[-1] if len(words) > 1 else sname
                lines.append(f"    p_{cvar}_{svar} = {groups[holder]}.add_parser({leaf_name!r})")
                for plan in (leaf_index.get((cname, sname)) or {}).get("plans", []):
                    lines.append(_render_plan("    ", f"p_{cvar}_{svar}", plan))
                lines.append("    p_" + cvar + "_" + svar + ".set_defaults(_binding=" + repr((cname, sname)) + ")")
    lines += ["    return parser",
              "",
              "",
              "def _call(bound, values, deps):",
              "    action = bound[0]",
              "    spec = ADAPTERS[action]",
              "    service = deps['services'][_sanitize(spec['service'])]",
              "    method = getattr(service, _sanitize(spec['method']))",
              "    present = {_normalize(k): v for k, v in values.items()}",
              "    argv = spec.get('argv', {})",
              "    targets = spec.get('targets', {})",
              "    assembled = set(spec.get('assembled', []))",
              "    grouped = {}",
              "    for field_name, (target_param, kind, required) in spec['fields']:",
              "        if field_name in assembled:",
              "            continue  # built from its sibling fields, not from argv",
              "        dest = argv.get(field_name)",
              "        given = present.get(_normalize(dest)) if dest is not None else None",
              "        # An absent no-value flag parses as False: it was not given, so the",
              "        # method's own default applies (`member list` without --active-only",
              "        # lists everyone, not the inactive).",
              "        if given is None or given is False:",
              "            if required and given is None:",
              "                raise ValueError(f\"missing required field {field_name!r} for {action!r}\")",
              "            if given is None and spec.get('creates') and str(field_name).endswith('date') and str(field_name) not in ('due_date', 'return_date', 'start_date', 'end_date', 'birth_date'):",
              "                given = datetime.date.today()",
              "            else:",
              "                continue",
              "        value = _transform(kind, given, field_name)",
              "        if targets.get(target_param) and targets[target_param].startswith('__mapping__:'):",
              "            grouped.setdefault(target_param, {})[field_name] = value",
              "        elif targets.get(target_param) is not None:",
              "            grouped.setdefault(target_param, {})[field_name] = value",
              "        else:",
              "            grouped[target_param] = value",
              "    call_kwargs = {}",
              "    for target_param, value in grouped.items():",
              "        model_name = targets.get(target_param)",
              "        if model_name and model_name.startswith('__mapping__:'):",
              "            call_kwargs[_sanitize(target_param)] = value",
              "        elif model_name is not None and isinstance(value, dict):",
              "            call_kwargs[_sanitize(target_param)] = getattr(models, model_name)(**value)",
              "        else:",
              "            call_kwargs[_sanitize(target_param)] = value",
              "    return method(**call_kwargs)",
              "",
              "",
              "def _sanitize(text):",
              '    cleaned = "".join(c if c.isalnum() or c == "_" else "_" for c in str(text))',
              '    cleaned = cleaned.strip("_") or "opt"',
              '    return "_" + cleaned if cleaned[:1].isdigit() else cleaned',
              "",
              "",
              "def build_cli(db_path=None):",
              "    store = Store(db_path, SCHEMA)",
              "    repos = {cls_name: getattr(repositories, cls_name)(store) for cls_name in REPOSITORIES}",
              "    hired = {cls_name: getattr(services, cls_name)(repos) for cls_name in SERVICES}",
              "    entities = {_normalize(name): getattr(models, name) for name in MODELS}",
              "    return build_parser(), {'store': store, 'repos': repos,",
              "                           'services': {**repos, **hired},",
              "                           'entities': entities}",
              "",
              "",
              "def main(argv=None):",
              "    parser = build_parser()",
              "    args = parser.parse_args(argv)",
              "    _, deps = build_cli(args.db or DEFAULT_DB)",
              "    try:",
              "        return dispatch(parser, args, deps)",
              "    finally:",
              "        deps['store'].close()",
              "",
              "",
              "def dispatch(parser, args, deps):",
              "    \"\"\"Run one parsed command against shared dependencies.\"\"\"",
              "    binding = (getattr(args, '_binding', None)",
              "               or getattr(args, '_parent_binding', None))",
              "    if binding is None:",
              "        parser.print_usage()",
              "        return 2",
              "    bound = BINDINGS.get(tuple(binding))",
              "    if bound is None:",
              "        print(f\"no adapter bound for {' '.join(binding)} — not implemented\")",
              "        return 1",
              "    values = {key: value for key, value in vars(args).items()",
              "              if key not in ('command', 'subcommand', '_binding',",
              "                             '_parent_binding', 'db')}",
              "    choice, present = _choose(bound, values)",
              "    trouble = _incomplete(choice, bound, present)",
              "    if trouble:",
              "        print(f\"error: {' '.join(binding)}: {trouble}\")",
              "        return 1",
              "    try:",
              "        _show(_call(choice, values, deps))",
              "    except Exception as error:",
              "        print(f\"error: {_error_text(error)}\")",
              "        return 1",
              "    return 0",
              "",
              "",
              'if __name__ == "__main__":',
              "    sys.exit(main())",
              ""]
    return "\n".join(lines) + "\n"

