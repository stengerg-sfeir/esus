"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(LookupError):
    """Raised when a customer is requested but not found in the database by customer_id."""


class InvalidOrderStatusError(ValueError):
    """Raised when an order status is set to a value not in the allowed set (e.g., 'pending', 'shipped', 'cancelled')."""


class InvalidProductStockError(ValueError):
    """Raised when a product stock quantity is set to a negative value."""


class MalformedProductSearchError(ValueError):
    """Raised when a product search query contains invalid or malformed input (e.g., non-string filters or unsupported search criteria)."""


class OrderCancellationConflictError(RuntimeError):
    """Raised when attempting to cancel an order that is already cancelled or in a status that does not allow cancellation (e.g., 'shipped')."""


class OrderNotFoundError(LookupError):
    """Raised when an order is requested but not found in the database by order_id."""


class ProductNotFoundError(LookupError):
    """Raised when a product is requested but not found in the database by product_id."""
