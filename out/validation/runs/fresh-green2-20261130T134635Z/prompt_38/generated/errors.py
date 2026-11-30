"""Application errors, one class per registered failure."""



from __future__ import annotations

class DocumentNotFoundError(LookupError):
    """Raised when a document with the specified id is not found in the system."""


class UserNotFoundError(LookupError):
    """Raised when a user with the specified id is not found in the system."""
