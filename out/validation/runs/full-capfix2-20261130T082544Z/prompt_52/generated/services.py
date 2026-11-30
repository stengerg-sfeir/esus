"""Services. A method with the same name as a repository method delegates
to it; anything else raises NotImplementedError with its work order.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Union

import calendar
import csv
import datetime
import json

import models
import errors
from store import match_criterion


def _holds(actual, operator, expected):
    """Twin of `store._holds`: the operators filter composition reuses."""
    if operator == "eq":
        return actual == expected
    if operator == "ge":
        return actual is not None and actual >= expected
    if operator == "le":
        return actual is not None and actual <= expected
    if operator == "gt":
        return actual is not None and actual > expected
    if operator == "lt":
        return actual is not None and actual < expected
    raise ValueError(f"unknown operator {operator!r}")


def _as_date(value):
    """Accept an ISO string or a date object; return a date or None."""
    if value is None or isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value))



class BookAvailabilityCheckService:

    def __init__(self, repos):
        self._repos = repos


    def check_book_availability_for_borrow(self, bookId: int = None) -> bool:
        """Checks if a book is available for borrowing at the time of request. [llm-written by server — review]"""
        records = self._repos['BorrowRecordRepository'].read_all(book_id=bookId)
        for record in records:
            if record.return_date is None:
                return False
        return True


class BookAvailabilityService:

    def __init__(self, repos):
        self._repos = repos


    def booksearch(self, query: str = None, maxResults: str = None) -> list[models.Book]:
        """Booksearch. [llm-written by server — review]"""
        records = self._repos['BookRepository'].read_all()
        results = []
        if query is None:
            return results
        query = query.lower()
        for record in records:
            if record.title is not None and query in record.title.lower():
                results.append(record)
            if record.author is not None and query in record.author.lower():
                results.append(record)
            if record.isbn is not None and query in record.isbn.lower():
                results.append(record)
        if maxResults is not None:
            max_results = int(maxResults)
            if max_results > 0:
                results = results[:max_results]
        return results

    def is_book_available(self, bookId: int = None) -> bool:
        """Checks if a book is currently available for borrowing. [llm-written by server — review]"""
        records = self._repos['BorrowRecordRepository'].read_all(book_id=bookId)
        for record in records:
            if record.return_date is None:
                return False
        return True


class BookBorrowingService:

    def __init__(self, repos):
        self._repos = repos


    def borrow_book(self, memberId: int = None, bookId: int = None) -> None:
        """Borrows a book by a member, reserving it and updating its status. [pattern STATE_TRANSITION_GUARD: no mechanical reading]"""
        raise NotImplementedError(
            "BookBorrowingService.borrow_book: pattern STATE_TRANSITION_GUARD: no mechanical reading")


class BookService:

    def __init__(self, repos):
        self._repos = repos


    def read_all_books(self) -> list[models.Book]:
        """Lists every Book. [composes BookRepository.read_all over READ_ALL]"""
        records = self._repos['BookRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_book_by_id(self, book_id: int = None) -> models.Book | None:
        """Reads one Book by its key. [mechanical standard read]"""
        return self._repos['BookRepository'].read_one(book_id)

    def update_book_availability_status(self, bookId: int = None, newStatus: str = None) -> None:
        """Updates the availability status of a book based on borrow or return events. [mechanical return]"""
        records = self._repos['BorrowRecordRepository'].read_all(bookId=bookId)
        for record in records:
            if getattr(record, 'return_date', None) is not None:
                continue
            self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
            self._repos['BookRepository'].update(book_id=bookId, available_status=True)
            return
        raise errors.BorrowRecordNotFoundError('borrow record not found')


class BookStatusService:

    def __init__(self, repos):
        self._repos = repos


    def set_book_status(self, bookId: int = None, status: str = None) -> None:
        """Sets the status of a book to 'available' or 'borrowed' based on borrow or return events. [mechanical return]"""
        records = self._repos['BorrowRecordRepository'].read_all(bookId=bookId)
        for record in records:
            if getattr(record, 'return_date', None) is not None:
                continue
            self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
            self._repos['BookRepository'].update(book_id=bookId, available_status=True)
            return
        raise errors.BorrowRecordNotFoundError('borrow record not found')


class BorrowingAnalyticsService:

    def __init__(self, repos):
        self._repos = repos


    def get_most_borrowed_books(self) -> list[models.Book]:
        """Returns the list of books that have been borrowed the most in the last 30 days. [llm-written by server — review]"""
        records = self._repos['BorrowRecordRepository'].read_all()
        borrowed_books = {}
        for record in records:
            if record.return_date is not None:
                continue
            book = self._repos['BookRepository'].read_one(book_id=record.book_id)
            if book is None:
                continue
            borrowed_books[book.book_id] = borrowed_books.get(book.book_id, 0) + 1
        sorted_books = sorted(borrowed_books.items(), key=lambda x: x[1], reverse=True)
        result = []
        for book_id, count in sorted_books:
            book = self._repos['BookRepository'].read_one(book_id=book_id)
            if book is not None:
                result.append(book)
        return result


class BorrowingService:

    def __init__(self, repos):
        self._repos = repos


    def return_book(self, borrowId: int = None) -> None:
        """Returns a borrowed book, updating its availability status to 'available'. [mechanical return]"""
        record = self._repos['BorrowRecordRepository'].read_one(borrowId)
        if record is None:
            raise errors.BorrowRecordNotFoundException
        self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
        self._repos['BookRepository'].update(book_id=record.book_id, available_status=True)
        return


class BorrowingStatusService:

    def __init__(self, repos):
        self._repos = repos


    def get_current_borrow_status(self, bookId: int = None) -> str:
        """Returns the current borrowing status of a book, indicating whether it is available or borrowed. [mechanical return]"""
        records = self._repos['BorrowRecordRepository'].read_all(bookId=bookId)
        for record in records:
            if getattr(record, 'return_date', None) is not None:
                continue
            self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
            self._repos['BookRepository'].update(book_id=bookId, available_status=True)
            return
        raise errors.BorrowRecordNotFoundError('borrow record not found')


class BorrowingStatusUpdateService:

    def __init__(self, repos):
        self._repos = repos


    def update_borrow_status_after_return(self, borrowId: int = None) -> None:
        """Updates the borrow status of a book after a successful return, making it available again. [mechanical return]"""
        record = self._repos['BorrowRecordRepository'].read_one(borrowId)
        if record is None:
            raise errors.BorrowRecordNotFoundException
        self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
        self._repos['BookRepository'].update(book_id=record.book_id, available_status=True)
        return


class BorrowingValidationGuardService:

    def __init__(self, repos):
        self._repos = repos


    def validate_borrow_request_precondition(self, bookId: int = None) -> bool:
        """Validates that a book is not already borrowed before allowing a borrow request. [llm-written by server — review]"""
        book = self._repos['BookRepository'].read_one(bookId)
        if book is None:
            return False
        if not book.available_status:
            return False
        return True


class BorrowingValidationService:

    def __init__(self, repos):
        self._repos = repos


    def validate_borrow_request(self, memberId: int = None, bookId: int = None) -> bool:
        """Validates a borrow request before confirmation, ensuring the book is available and the member is valid. [llm-written by server — review]"""
        book = self._repos['BookRepository'].read_one(bookId)
        if book is None:
            return False
        if not book.available_status:
            return False
        member = self._repos['MemberRepository'].read_one(memberId)
        if member is None:
            return False
        return True


class MemberBorrowingHistoryService:

    def __init__(self, repos):
        self._repos = repos


    def get_member_borrow_history(self, memberId: int = None) -> list[models.BorrowRecord]:
        """Returns the borrowing history of a member, including borrow and return dates. [composes BorrowRecordRepository.read_all over FILTER_BY_FIELD: by parameter shape]"""
        records = self._repos['BorrowRecordRepository'].read_all()
        criteria = []
        if memberId is not None:
            criteria.append(('member_id', 'eq', memberId))
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out


class MemberBorrowingService:

    def __init__(self, repos):
        self._repos = repos


    def get_member_borrow_count(self, memberId: int = None) -> int:
        """Returns the number of books borrowed by a member. [llm-written by server — review]"""
        records = self._repos['BorrowRecordRepository'].read_all(member_id=memberId)
        count = 0
        for record in records:
            if record.return_date is None:
                count += 1
        return count


class MemberService:

    def __init__(self, repos):
        self._repos = repos


    def read_all_members(self) -> list[models.Member]:
        """Lists every Member. [composes MemberRepository.read_all over READ_ALL]"""
        records = self._repos['MemberRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_member_by_id(self, member_id: int = None) -> models.Member | None:
        """Reads one Member by its key. [mechanical standard read]"""
        try:
            return self._repos['MemberRepository'].read_one(member_id)
        except errors.MemberNotFoundException:
            return None

    def validate_member_borrowing_eligibility(self, memberId: int = None) -> bool:
        """Validates whether a member is eligible to borrow books based on their borrowing history and rules. [llm-written by server — review]"""
        records = self._repos['BorrowRecordRepository'].read_all(member_id=memberId)
        for record in records:
            if record.return_date is not None:
                continue
            return False
        return True
