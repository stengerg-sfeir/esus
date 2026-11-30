"""Application errors, one class per registered failure."""



from __future__ import annotations

class CategoryNotFoundError(LookupError):
    """Raised when a requested category is not found in the database."""


class CustomerNotFoundError(LookupError):
    """Raised when a requested customer is not found in the database."""


class InsufficientStockError(ValueError):
    """Raised when attempting to confirm an order that would result in insufficient stock for one or more products."""


class InvalidOrderReferenceError(ValueError):
    """Raised when an order or invoice reference is invalid or malformed."""


class InvalidProductCategoryError(ValueError):
    """Raised when a product is assigned to a category that does not exist."""


class InvoiceNotFoundError(LookupError):
    """Raised when a requested invoice is not found in the database."""


class MissingRequiredFieldError(ValueError):
    """Raised when required fields (like customer_id, product_id, or quantity) are missing in an order or order item."""


class OrderAlreadyConfirmedError(RuntimeError):
    """Raised when attempting to confirm an order that is already confirmed."""


class OrderCannotBeCancelledError(RuntimeError):
    """Raised when attempting to cancel an order that is not confirmed."""


class OrderCannotBeShippedError(RuntimeError):
    """Raised when attempting to ship an order that is not confirmed."""


class OrderItemNotFoundError(LookupError):
    """Raised when a requested order item is not found in the database."""


class OrderNotFoundError(LookupError):
    """Raised when a requested order is not found in the database."""


class ProductNotFoundError(LookupError):
    """Raised when a requested product is not found in the database."""
