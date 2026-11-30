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



class AvailabilityService:

    def __init__(self, repos):
        self._repos = repos


    def update_book_availability(self, book_id: int = None, newStatus: str = None) -> None:
        """Updates the availability status of a book based on borrow or return events. [mechanical return]"""
        records = self._repos['BorrowRecordRepository'].read_all(book_id=book_id)
        for record in records:
            if getattr(record, 'return_date', None) is not None:
                continue
            self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
            self._repos['BookRepository'].update(book_id=book_id, available_status=True)
            return
        raise ValueError('borrow record not found')


class BookService:

    def __init__(self, repos):
        self._repos = repos


    def get_book_by_id(self, book_id: int = None) -> models.Book:
        """Retrieves a book by its book ID. [delegates to BookRepository.read_one — renamed from get_book_by_id]"""
        return self._repos['BookRepository'].read_one(book_id)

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

    def update_book(self, book_id: int = None, title: str = None, author: str = None, isbn: str = None, available_status: bool = None, borrow_status: str = None) -> None:
        """Updates an existing Book. [mechanical CRUD wrapper]"""
        self._repos['BookRepository'].update(book_id=book_id, title=title, author=author, isbn=isbn, available_status=available_status, borrow_status=borrow_status)


class BookStatusService:

    def __init__(self, repos):
        self._repos = repos


    def booksearch(self, title: str = None) -> list[models.Book]:
        """Booksearch. [mechanical multi-filter search]"""
        records = self._repos['BookRepository'].findBookByTitle(title=title)
        result = []
        for record in records:
            result.append(record)
        return result

    def bookstock(self, book_id: int = None) -> None:
        """Bookstock. [no pattern entry and an ambiguous method name]"""
        raise NotImplementedError(
            "BookStatusService.bookstock: no pattern entry and an ambiguous method name")

    def is_book_available(self, book_id: int = None) -> bool:
        """Checks if a book is currently available for borrowing. [llm-written by server — review]"""
        book = self._repos['BookRepository'].read_one(book_id)
        if book is None:
            return False
        return book.available_status


class BorrowHistoryService:

    def __init__(self, repos):
        self._repos = repos


    def get_borrow_history_for_book(self, book_id: int = None) -> list[models.BorrowRecord]:
        """Retrieves the borrow history for a specific book. [llm-written by server — review]"""
        records = self._repos['BorrowRecordRepository'].get_borrow_records_by_book_id(book_id=book_id)
        return records


class BorrowingPolicyService:

    def __init__(self, repos):
        self._repos = repos


    def check_maximum_borrow_limit(self, member_id: int = None) -> bool:
        """Checks if a member has reached their maximum borrow limit. [llm-written by server — review]"""
        records = self._repos['BorrowRecordRepository'].read_all(member_id=member_id)
        active_borrows = 0
        for record in records:
            if record.return_date is None:
                active_borrows += 1
        return active_borrows < 3


class BorrowingService:

    def __init__(self, repos):
        self._repos = repos


    def return_book(self, book_id: int = None, member_id: int = None) -> None:
        """Returns a borrowed book, updating its status to available and removing the borrow record. [mechanical return]"""
        records = self._repos['BorrowRecordRepository'].read_all(book_id=book_id, member_id=member_id)
        for record in records:
            if getattr(record, 'return_date', None) is not None:
                continue
            self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
            self._repos['BookRepository'].update(book_id=book_id, available_status=True)
            return
        raise ValueError('borrow record not found')


class BorrowRecordService:

    def __init__(self, repos):
        self._repos = repos


    def create_borrow_record(self, book_id: int = None, member_id: int = None, borrow_date: Any = None, return_date: Any = None) -> None:
        """Creates a new BorrowRecord. [mechanical borrow + availability]"""
        member = self._repos['MemberRepository'].findMemberByEmail(member_id)
        if member is None:
            raise errors.MemberNotFoundException
        book = self._repos['BookRepository'].read_one(book_id)
        if book is None:
            raise errors.BookNotFoundException
        if not book.available_status:
            raise errors.BookNotFoundException
        self._repos['BorrowRecordRepository'].create(member_id=member_id, book_id=book_id, borrow_date=datetime.datetime.now())
        self._repos['BookRepository'].update(book_id=book_id, available_status=False)
        return None

    def get_borrow_records_by_member(self, member_id: int = None) -> list[models.BorrowRecord]:
        """Retrieves all borrow records for a specific member. [delegates the list filter to read_all]"""
        return self._repos['BorrowRecordRepository'].read_all(member_id=member_id)

    def read_all_borrow_records(self) -> list[models.BorrowRecord]:
        """Lists every BorrowRecord. [composes BorrowRecordRepository.read_all over READ_ALL]"""
        records = self._repos['BorrowRecordRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_borrow_record_by_id(self, borrow_id: int = None) -> models.BorrowRecord | None:
        """Reads one BorrowRecord by its key. [mechanical standard read]"""
        return self._repos['BorrowRecordRepository'].read_one(borrow_id)


class BorrowStatusService:

    def __init__(self, repos):
        self._repos = repos


    def get_borrow_status(self, book_id: int = None) -> str:
        """Gets the current borrow status of a book. [mechanical borrow status]"""
        record = self._repos['BookRepository'].read_one(book_id=book_id)
        if record is None:
            return None
        return getattr(record, 'borrow_status', None)


class BorrowValidationService:

    def __init__(self, repos):
        self._repos = repos


    def validate_return_request(self, book_id: int = None, member_id: int = None) -> bool:
        """Validates a return request to ensure the book was previously borrowed by the member. [mechanical return]"""
        records = self._repos['BorrowRecordRepository'].read_all(book_id=book_id, member_id=member_id)
        for record in records:
            if getattr(record, 'return_date', None) is not None:
                continue
            self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
            self._repos['BookRepository'].update(book_id=book_id, available_status=True)
            return
        raise ValueError('borrow record not found')


class LibraryReportService:

    def __init__(self, repos):
        self._repos = repos


    def get_overdue_books_report(self) -> list[models.Book]:
        """Generates a report of all books currently overdue in borrow records. [llm-written by server — review]"""
        records = self._repos['BorrowRecordRepository'].read_all()
        overdue_books = []
        for record in records:
            if record.return_date is not None:
                continue
            borrow_date = record.borrow_date
            today = datetime.datetime.now()
            if borrow_date is not None and today > borrow_date:
                book = self._repos['BookRepository'].read_one(book_id=record.book_id)
                if book is not None:
                    overdue_books.append(book)
        return overdue_books


class MemberSearchService:

    def __init__(self, repos):
        self._repos = repos


    def membersearch(self, name: str = None) -> list[models.Member]:
        """Membersearch. [mechanical multi-filter search]"""
        records = self._repos['MemberRepository'].findMemberByName(name=name)
        result = []
        for record in records:
            result.append(record)
        return result


class MemberService:

    def __init__(self, repos):
        self._repos = repos


    def get_member_by_id(self, member_id: int = None) -> models.Member:
        """Retrieves a member by their member ID. [delegates to MemberRepository.read_one — renamed from get_member_by_id]"""
        return self._repos['MemberRepository'].read_one(member_id)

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


class StockService:

    def __init__(self, repos):
        self._repos = repos


    def check_stock_availability(self, book_id: int = None) -> bool:
        """Checks if a book has available stock for borrowing. [llm-written by server — review]"""
        book = self._repos['BookRepository'].read_one(book_id)
        if book is None:
            return False
        return book.available_status


class ValidationService:

    def __init__(self, repos):
        self._repos = repos


    def validate_borrow_request(self, book_id: int = None, member_id: int = None) -> bool:
        """Validates a borrow request to ensure the book is available and the member exists. [llm-written by server — review]"""
        book = self._repos['BookRepository'].read_one(book_id)
        if book is None:
            return False
        if not book.available_status:
            return False
        member = self._repos['MemberRepository'].findMemberByEmail(member_id)
        if member is None:
            return False
        return True


def _atomic(method):
    """Run a multi-write service method in one store transaction."""
    def wrapper(self, *args, **kwargs):
        store = None
        for repo in self._repos.values():
            store = getattr(repo, '_store', None)
            if store is not None:
                break
        if store is None or not hasattr(store, 'transaction'):
            return method(self, *args, **kwargs)
        with store.transaction():
            return method(self, *args, **kwargs)
    wrapper.__name__ = method.__name__
    wrapper.__doc__ = method.__doc__
    wrapper.__wrapped__ = method
    return wrapper


for _name in ['create_borrow_record']:
    if hasattr(BorrowRecordService, _name):
        setattr(BorrowRecordService, _name, _atomic(getattr(BorrowRecordService, _name)))
