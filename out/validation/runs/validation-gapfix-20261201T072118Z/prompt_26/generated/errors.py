"""Application errors, one class per registered failure."""



from __future__ import annotations

class BookAlreadyLoanedError(RuntimeError):
    """Raised when an attempt is made to loan a book that is already actively borrowed."""


class BookNotFoundError(LookupError):
    """Raised when a requested book is not found in the system."""


class InvalidBookIdError(ValueError):
    """Raised when a book ID is provided that does not conform to expected format or constraints."""


class InvalidLoanDateError(ValueError):
    """Raised when a loan date is provided that is in the future or invalid."""


class InvalidMemberIdError(ValueError):
    """Raised when a member ID is provided that does not conform to expected format or constraints."""


class InvalidReturnDateError(ValueError):
    """Raised when a return date is provided that is before the loan date or invalid."""


class LoanNotFoundError(LookupError):
    """Raised when a requested loan is not found in the system."""


class MemberNotFoundError(LookupError):
    """Raised when a requested member is not found in the system."""
