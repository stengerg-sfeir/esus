"""Application errors, one class per registered failure."""



from __future__ import annotations

class DocumentNotFoundError(LookupError):
    """Raised when a document is requested by an ID that does not exist in the system."""


class UserNotFoundError(LookupError):
    """Raised when a user is requested by an ID that does not exist in the system."""
