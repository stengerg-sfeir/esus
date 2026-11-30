"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(KeyError):
    """Raised when trying to place an order for a customer that does not exist in the system."""


class InsufficientStockError(ValueError):
    """Raised when attempting to place an order containing a product that has insufficient stock."""


class OrderItemNotFoundError(LookupError):
    """Raised when attempting to reference an order item that does not exist in the order."""


class ProductNotFoundError(LookupError):
    """Raised when trying to access a product that does not exist in the system."""
