"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(KeyError):
    """Raised when attempting to place an order for a customer that does not exist in the system."""


class InsufficientStockError(ValueError):
    """Raised when a product in an order has insufficient stock to fulfill the requested quantity."""


class OrderItemNotFoundError(LookupError):
    """Raised when an order item is referenced but no corresponding order item exists in the database."""


class ProductNotFoundError(LookupError):
    """Raised when a product referenced in an order is not found in the product catalog."""
