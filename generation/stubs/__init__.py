"""LLM stub subsystem: parsing, prompts, checks, hints, reuse and filling."""

from . import checks, config, fallback, fallbacks, fill, hints, parser, prompt, repairs, reuse

_ALL_MODULES = (parser, prompt, checks, hints, reuse, fallbacks, repairs, fill, fallback)
for _module in _ALL_MODULES:
    for _name in dir(_module):
        if not _name.startswith("__"):
            globals()[_name] = getattr(_module, _name)

STORE_CONTRACT = config.STORE_CONTRACT
