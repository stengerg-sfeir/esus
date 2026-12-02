"""Shared stub constants."""

import re

from ..constants import STORE_CONTRACT

STUB_FILES = ("repositories.py", "services.py")


STUB_PROMPT_BUDGET = 24000  # chars of module text one prompt may carry

# A method body is tens to hundreds of tokens, not a document. A larger first
# attempt only gives a looping model more room; a truncated body is kept as a
# visible stub instead of retrying with the whole context.
BODY_MAX_NEW_TOKENS = 1024


BODY_IMPORTS = ("calendar", "csv", "json", "os", "re", "math", "time", "io",
                "random", "string", "collections", "itertools", "functools",
                "decimal", "uuid", "datetime", "pathlib", "sqlite3")

# A body that writes `Decimal(...)` needs the class, not just the module.
# The body prompt asks for plain code; the emitter owns the import.
BODY_FROM_IMPORTS = {"Decimal": "decimal"}


_FENCE_LINE = re.compile(r"^\s*```([A-Za-z0-9_+.-]*)\s*$")


_PYTHON_TAGS = ("python", "py", "python3")


_CODE_LINE = re.compile(
    r"^\s*(?:return|raise|yield|assert|pass|del|import|from|def|class|if|"
    r"elif|else|for|while|with|try|except|finally)\b"
    r"|^\s*[A-Za-z_][\w.\[\]'\"]*\s*[-+*/|&^%@]?=(?!=)")


_STATE_VERBS = {
    "confirm": "confirmed", "cancel": "cancelled", "ship": "shipped",
    "complete": "completed", "approve": "approved", "reject": "rejected",
    "close": "closed", "open": "opened", "activate": "active",
    "deactivate": "inactive", "archive": "archived",
    "restore": "restored", "publish": "published",
    "unpublish": "unpublished", "suspend": "suspended",
}


_OPERATOR_SYNONYMS = {"is": "eq", "==": "eq", "=": "eq", "equals": "eq",
                      "<": "lt", ">": "gt", "<=": "le", ">=": "ge"}

