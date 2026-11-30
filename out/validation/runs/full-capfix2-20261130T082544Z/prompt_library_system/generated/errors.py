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


class InvalidLoanStatusError(ValueError):
    """Raised when an invalid loan status (e.g., 'invalid') is provided during loan operations."""


class LoanNotFoundError(LookupError):
    """Raised when a loan is requested by ID but does not exist in the database."""


class MalformedQueryError(ValueError):
    """Raised when a search query is provided but cannot be processed due to invalid or missing input."""


class MemberNotFoundError(LookupError):
    """Raised when a member is requested by ID but does not exist in the database."""


class MissingRequiredFieldError(ValueError):
    """Raised when a required field (e.g., title, isbn, member_id, book_id) is missing in a command request."""
