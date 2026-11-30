"""Application errors, one class per registered failure."""



from __future__ import annotations

class CategoryNotFoundError(LookupError):
    """Raised when a requested category is not found in the system."""


class CategoryStillHasProductsError(RuntimeError):
    """Raised when an attempt is made to delete a category that still has products assigned to it."""


class ProductNotFoundError(LookupError):
    """Raised when a requested product is not found in the system."""
