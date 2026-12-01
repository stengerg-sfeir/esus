"""Application errors, one class per registered failure."""



from __future__ import annotations

class AlreadyReturnedLoanError(RuntimeError):
    """Raised when an attempt is made to return a loan that is already marked as returned."""


class AuthorNotFoundError(LookupError):
    """Raised when an author is requested by ID but does not exist in the database."""


class BookNotFoundError(LookupError):
    """Raised when a book is requested by ID but does not exist in the database."""


class InvalidBookCopiesError(ValueError):
    """Raised when a book is attempted to be added with a negative number of available copies."""


class InvalidBookIdError(ValueError):
    """Raised when a book ID is provided that does not exist in the database during borrowing or return operations."""


class InvalidMemberIdError(ValueError):
    """Raised when a member ID is provided that does not exist in the database during borrowing or return operations."""


class LoanNotFoundError(LookupError):
    """Raised when a loan is requested by ID but does not exist in the database."""


class MemberNotFoundError(LookupError):
    """Raised when a member is requested by ID but does not exist in the database."""
