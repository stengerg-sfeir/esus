"""Repository emitter package: emitter, shared helpers and body families."""

from . import common, crud, emit, queries, slots, stock

_MODULES = (common, crud, queries, stock, slots, emit)
for _module in _MODULES:
    for _name in dir(_module):
        if not _name.startswith("__"):
            globals()[_name] = getattr(_module, _name)

del _module, _name
