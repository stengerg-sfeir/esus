"""Application errors, one class per registered failure."""



from __future__ import annotations

class ProductNotFoundError(LookupError):
    """Raised when a product is looked up by product_id and no product with that ID exists in the system."""
