"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(LookupError):
    """Raised when a customer with the specified id is not found in the customer registry."""


class InvoiceLineNotFoundError(LookupError):
    """Raised when an invoice line with the specified line_id is not found in the invoice line registry."""


class InvoiceNotFoundError(LookupError):
    """Raised when an invoice with the specified id is not found in the invoice registry."""


class ProductNotFoundError(LookupError):
    """Raised when a product with the specified id is not found in the product registry."""
