"""Application errors, one class per registered failure."""



from __future__ import annotations

class InsufficientStockError(RuntimeError):
    """Raised when a sale request requires more stock than is currently available for the product."""


class InvalidQuantityError(ValueError):
    """Raised when a sale quantity is negative or zero, as sales must involve a positive number of items."""


class ProductNotFoundError(LookupError):
    """Raised when a product is referenced in a sale but does not exist in the inventory system."""
