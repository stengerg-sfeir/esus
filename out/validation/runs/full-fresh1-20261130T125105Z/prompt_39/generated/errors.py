"""Application errors, one class per registered failure."""



from __future__ import annotations

class InvalidOrderStatusError(ValueError):
    """Raised when an order status is set to a value not in the allowed status list (e.g., 'pending', 'completed', 'cancelled')."""


class InvalidProductIdError(ValueError):
    """Raised when a product ID is provided that does not match the expected format or constraints."""


class InvalidUserIdError(ValueError):
    """Raised when a user ID is provided that does not match the expected format or constraints."""


class OrderNotFoundError(LookupError):
    """Raised when an order with a specified order_id is not found in the system."""


class ProductNotFoundError(LookupError):
    """Raised when a product with a specified product_id is not found in the system."""


class UnauthorizedAccessError(PermissionError):
    """Raised when a non-admin user attempts to perform an action restricted to administrators, such as modifying a product or user."""


class UserNotFoundError(LookupError):
    """Raised when a user with a specified user_id is not found in the system."""
