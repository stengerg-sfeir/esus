"""Application errors, one class per registered failure."""



from __future__ import annotations

class CategoryNotFoundError(LookupError):
    """Raised when a requested category is not found in the database."""


class CustomerNotFoundError(LookupError):
    """Raised when a requested customer is not found in the database."""


class InsufficientStockError(ValueError):
    """Raised when attempting to confirm an order that would result in insufficient stock for one or more products."""


class InvalidOrderItemProductError(ValueError):
    """Raised when an order item references a product that does not exist."""


class InvalidOrderItemQuantityError(ValueError):
    """Raised when an order item has a quantity that is less than or equal to zero."""


class InvalidProductCategoryError(ValueError):
    """Raised when a product is assigned to a category that does not exist."""


class InvoiceNotFoundError(LookupError):
    """Raised when a requested invoice is not found in the database."""


class OrderAlreadyConfirmedError(RuntimeError):
    """Raised when attempting to confirm an order that is already confirmed."""


class OrderCannotBeCancelledAfterShipmentError(RuntimeError):
    """Raised when attempting to cancel an order that has already been shipped."""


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
