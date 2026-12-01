"""Program rendering: all generated files for one extracted context."""

import os

from kernel import codegen
from kernel.consistency.naming import normalize

from generation.constants import STORE_CONTRACT
from generation.emitters.cli import emit_cli
from generation.emitters.gui import emit_gui_pyimgui, gui_backend
from generation.emitters.models import emit_errors, emit_init, emit_models
from generation.emitters.repositories import emit_repositories
from generation.emitters.schema import emit_schema
from generation.emitters.services import emit_services
from generation.surface import _leaf_node, _adapt_route_options, _filter_commands


def _repo_index(ctx):
    """Normalized repo method name -> `[(repo_class, method)]` in ports order."""
    index = {}
    for repo in ctx["repositories"]:
        cls = codegen.sanitize(repo.get("interface_name") or repo.get("entity"), "Repository")
        for method in repo.get("methods") or []:
            if isinstance(method, dict) and method.get("name"):
                index.setdefault(normalize(method["name"]), []).append((cls, method))
    return index


def render_program(ctx, stats):
    """Every file of the package as `{filename: text}`."""
    stats.setdefault("skipped_options", [])
    stats.setdefault("unmapped", [])
    stats.setdefault("dead_options", [])
    repo_index = _repo_index(ctx)
    files = {
        "models.py": emit_models(ctx),
        "errors.py": emit_errors(ctx),
        "repositories.py": emit_repositories(ctx, stats),
        "services.py": emit_services(ctx, repo_index, stats),
        "schema.py": emit_schema(ctx),
    }
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "kernel", STORE_CONTRACT.template),
              encoding="utf-8") as handle:
        files["store.py"] = handle.read()
    from kernel.consistency.checks_surface import COMMAND_VERB_STEMS
    invocation = (ctx["components"].get("facade") or {}).get("invocation") or {}
    bindings, unmapped = codegen.bind_commands(ctx["adapters"], invocation, COMMAND_VERB_STEMS)
    for item in unmapped:
        if item not in stats["unmapped"]:
            stats["unmapped"].append(item)
    stats["bindings"] = {f"{c} {s}" if s else c: (b[0], b[1]) if b else None
                         for (c, s), b in bindings.items()}
    files["cli.py"] = emit_cli(ctx, bindings, stats)
    files["__init__.py"] = emit_init(ctx, stats)
    return files

