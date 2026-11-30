"""Application errors, one class per registered failure."""



from __future__ import annotations

class InvalidOrderStatusError(ValueError):
    """Raised when an order status is set to a value not in the allowed status list (e.g., 'completed', 'pending', 'cancelled')."""


class InvalidProductPriceError(ValueError):
    """Raised when a product price is set to a negative or non-numeric value."""


class MissingRequiredFieldError(ValueError):
    """Raised when a required field (e.g., user email, product name) is missing or empty during creation."""


class OrderNotFoundError(LookupError):
    """Raised when an order with a specified order_id is not found in the system."""


class ProductNotFoundError(LookupError):
    """Raised when a product with a specified product_id is not found in the system."""


class UnauthorizedAccessError(PermissionError):
    """Raised when a non-admin user attempts to perform an action restricted to administrators, such as modifying a product or user."""


class UserNotFoundError(LookupError):
    """Raised when a user with a specified user_id is not found in the system."""
