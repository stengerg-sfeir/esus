"""Application errors, one class per registered failure."""



from __future__ import annotations

class BookAlreadyBorrowedException(RuntimeError):
    """Raised by BorrowingService.confirm_order when the requested operation is not valid."""


class BookNotAvailableException(RuntimeError):
    """Raised by BorrowingService.confirm_order when the requested operation is not valid."""


class BookNotBorrowedException(RuntimeError):
    """Raised by BorrowingService.return_book when the requested operation is not valid."""


class BorrowRecordNotFoundException(LookupError):
    """Raised by BorrowingService.cancel_order when the requested operation is not valid."""


class MemberNotFoundException(LookupError):
    """Raised by BorrowingService.confirm_order when the requested operation is not valid."""
