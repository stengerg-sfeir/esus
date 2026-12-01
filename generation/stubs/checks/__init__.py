"""Stub-body checks package: refusals, normalisers and contract complaints."""

from . import body, calls, common, contracts, normalisers, refusals, repository, store

_MODULES = (common, refusals, store, normalisers, calls, contracts, repository, body)
for _module in _MODULES:
    for _name in dir(_module):
        if not _name.startswith("__"):
            globals()[_name] = getattr(_module, _name)

del _module, _name
