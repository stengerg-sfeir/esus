"""Application errors, one class per registered failure."""



from __future__ import annotations

class ArtworkAlreadySoldError(KeyError):
    """Raised when trying to assign a sold artwork to an exhibition room."""


class GalleryRoomFullError(RuntimeError):
    """Raised when attempting to assign an artwork with status 'on_display' to an exhibition room that would exceed its max_artworks limit."""


class InvalidArtworkPricingError(ValueError):
    """Raised when an artwork's asking price is less than or equal to its acquisition cost."""
