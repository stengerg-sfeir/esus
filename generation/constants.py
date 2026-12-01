"""Constants shared by the generator, its stubs and the CLI entrypoint."""

from kernel.store_contract import DEFAULT_STORE

GENERATED_DIR = "generated"
STORE_CONTRACT = DEFAULT_STORE

FALLBACK_TEMPERATURE = 0.0
FALLBACK_SEED = 20261012
HINT_TEMPERATURE = 0.3
HINT_SEED = FALLBACK_SEED + 7919
DEFAULT_STUB_CONTEXT = "exact"

METHOD_REPAIRS_NAME = "method_repairs.json"

HEADER_IMPORTS = """from dataclasses import dataclass
from decimal import Decimal
import datetime
from typing import Any, Dict, List, Literal, Optional
"""

GUI_BACKENDS = ("pyimgui",)
