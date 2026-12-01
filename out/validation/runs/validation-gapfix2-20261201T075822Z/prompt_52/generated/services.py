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


    def create_book(self, title: str = None, author: str = None, isbn: str = None, available_status: bool = None, borrow_status: str = None) -> None:
        """Creates a new Book. [mechanical CRUD wrapper]"""
        if title is None or author is None or isbn is None or available_status is None or borrow_status is None:
            raise ValueError('missing required field')
        self._repos['BookRepository'].create(title=title, author=author, isbn=isbn, available_status=available_status, borrow_status=borrow_status)

    def delete_book(self, book_id: int = None) -> None:
        """Deletes an existing Book. [mechanical CRUD wrapper]"""
        self._repos['BookRepository'].delete(book_id=book_id)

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


    def is_book_available(self, book_id: int = None) -> bool:
        """Checks if a book is currently available for borrowing. [mechanical availability check]"""
        record = self._repos['BookRepository'].read_one(book_id)
        if record is None:
            return False
        return bool(getattr(record, 'available_status', False))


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
        return active_borrows < 5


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
        member = self._repos['MemberRepository'].read_one(member_id)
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

    def delete_borrow_record(self, borrow_id: int = None) -> None:
        """Deletes an existing BorrowRecord. [llm-written by server — review]"""
        record = self._repos['BorrowRecordRepository'].read_one(borrow_id=borrow_id)
        if record is None:
            raise errors.BookNotFoundException
        self._repos['BorrowRecordRepository'].delete(borrow_id=borrow_id)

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

    def update_borrow_record(self, borrow_id: int = None, book_id: int = None, member_id: int = None, borrow_date: Any = None, return_date: Any = None) -> None:
        """Updates an existing BorrowRecord. [mechanical borrow + availability]"""
        member = self._repos['MemberRepository'].read_one(member_id)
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
            if record.return_date is None:
                book = self._repos['BookRepository'].read_one(book_id=record.book_id)
                if book is not None and (not book.available_status):
                    overdue_books.append(book)
        return overdue_books


class MemberService:

    def __init__(self, repos):
        self._repos = repos


    def create_member(self, name: str = None, email: str = None) -> None:
        """Creates a new Member. [mechanical CRUD wrapper]"""
        if name is None or email is None:
            raise ValueError('missing required field')
        self._repos['MemberRepository'].create(name=name, email=email)

    def delete_member(self, member_id: int = None) -> None:
        """Deletes an existing Member. [mechanical CRUD wrapper]"""
        self._repos['MemberRepository'].delete(member_id=member_id)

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

    def update_member(self, member_id: int = None, name: str = None, email: str = None) -> None:
        """Updates an existing Member. [mechanical CRUD wrapper]"""
        self._repos['MemberRepository'].update(member_id=member_id, name=name, email=email)


class StockService:

    def __init__(self, repos):
        self._repos = repos


    def check_stock_availability(self, book_id: int = None) -> bool:
        """Checks if a book has available stock for borrowing. [llm-written by server — review]"""
        book = self._repos['BookRepository'].read_one(book_id)
        if book is None:
            return False
        return book.available_status is True


class ValidationService:

    def __init__(self, repos):
        self._repos = repos


    def validate_borrow_request(self, book_id: int = None, member_id: int = None) -> bool:
        """Validates a borrow request to ensure the book is available and the member exists. [mechanical borrow validation]"""
        book = self._repos['BookRepository'].read_one(book_id)
        if book is None:
            return False
        if not getattr(book, 'available_status', False):
            return False
        member = self._repos['MemberRepository'].read_one(member_id)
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


for _name in ['create_borrow_record', 'update_borrow_record']:
    if hasattr(BorrowRecordService, _name):
        setattr(BorrowRecordService, _name, _atomic(getattr(BorrowRecordService, _name)))
