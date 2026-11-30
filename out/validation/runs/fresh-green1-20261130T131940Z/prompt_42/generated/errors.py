"""Application errors, one class per registered failure."""



from __future__ import annotations

class CustomerNotFoundError(LookupError):
    """Raised by PurchaseHistoryService.get_customer_purchase_history when the requested operation is not valid."""
