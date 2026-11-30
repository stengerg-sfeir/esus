"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(LookupError):
    """Raised when a customer is requested but not found in the database by customer_id."""


class InsufficientStockError(ValueError):
    """Raised when attempting to add a product to an order that exceeds its available stock quantity."""


class InvalidFilterParameterError(ValueError):
    """Raised when an invalid filter parameter (e.g., unsupported search criteria) is provided during product search."""


class InvalidProductQuantityError(ValueError):
    """Raised when a product quantity is negative or zero during order product addition."""


class OrderCancellationFailedError(RuntimeError):
    """Raised when an order cancellation fails due to an inconsistent database state or transaction rollback."""


class OrderNotFoundError(LookupError):
    """Raised when an order is requested but not found in the database by order_id."""


class OrderStatusError(ValueError):
    """Raised when an invalid order status is provided during order creation or update."""


class ProductNotFoundError(LookupError):
    """Raised when a product is requested but not found in the database by product_id."""
