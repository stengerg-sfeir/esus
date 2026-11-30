"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(LookupError):
    """Raised when a customer is requested but not found in the database by customer_id."""


class DatabaseConnectionError(OSError):
    """Raised when the application fails to connect to the SQLite database due to file access issues or system errors."""


class FilePermissionError(PermissionError):
    """Raised when the application lacks permission to read or write the database file."""


class InvalidOrderStatusError(ValueError):
    """Raised when an invalid order status is provided during order creation or update."""


class InvalidQuantityError(ValueError):
    """Raised when a quantity in an order item is negative or non-numeric during order item creation or update."""


class OrderCancellationError(RuntimeError):
    """Raised when an order cannot be cancelled due to an invalid state (e.g., already cancelled or in a status that does not allow cancellation)."""


class OrderItemNotFoundError(LookupError):
    """Raised when an order item is requested but not found in the database by order_item_id."""


class OrderNotFoundError(LookupError):
    """Raised when an order is requested but not found in the database by order_id."""


class ProductNotFoundError(LookupError):
    """Raised when a product is requested but not found in the database by product_id."""
