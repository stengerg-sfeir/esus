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



class BookService:

    def __init__(self, repos):
        self._repos = repos


    def create_book(self, title: str = None, author: str = None, is_available: bool = None) -> None:
        """Creates a new Book. [mechanical CRUD wrapper]"""
        if title is None or author is None or is_available is None:
            raise ValueError('missing required field')
        self._repos['BookRepository'].create(title=title, author=author, is_available=is_available)

    def delete_book(self, id: int = None) -> None:
        """Deletes an existing Book. [mechanical CRUD wrapper]"""
        self._repos['BookRepository'].delete(id=id)

    def get_available_books(self) -> List[models.Book]:
        """Returns a list of books that are currently available (not actively borrowed). [mechanical availability list]"""
        records = self._repos['BookRepository'].read_all()
        return [record for record in records if getattr(record, 'is_available', None) is True]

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

    def read_book_by_id(self, id: int = None) -> models.Book | None:
        """Reads one Book by its key. [mechanical standard read]"""
        try:
            return self._repos['BookRepository'].read_one(id)
        except errors.BookNotFoundError:
            return None

    def update_book(self, id: int = None, title: str = None, author: str = None, is_available: bool = None) -> None:
        """Updates an existing Book. [mechanical CRUD wrapper]"""
        self._repos['BookRepository'].update(id=id, title=title, author=author, is_available=is_available)


class LoanService:

    def __init__(self, repos):
        self._repos = repos


    def create_loan(self, member_id: int = None, book_id: int = None, loan_date: Any = None, return_date: Any = None, is_active: bool = None) -> None:
        """Creates a new Loan. [mechanical CRUD wrapper]"""
        if member_id is None or book_id is None or loan_date is None or is_active is None:
            raise ValueError('missing required field')
        self._repos['LoanRepository'].create(member_id=member_id, book_id=book_id, loan_date=loan_date, return_date=return_date, is_active=is_active)

    def delete_loan(self, id: int = None) -> None:
        """Deletes an existing Loan. [mechanical CRUD wrapper]"""
        self._repos['LoanRepository'].delete(id=id)

    def read_all_loans(self) -> list[models.Loan]:
        """Lists every Loan. [composes LoanRepository.read_all over READ_ALL]"""
        records = self._repos['LoanRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_loan_by_id(self, id: int = None) -> models.Loan | None:
        """Reads one Loan by its key. [mechanical standard read]"""
        try:
            return self._repos['LoanRepository'].read_one(id)
        except errors.LoanNotFoundError:
            return None

    def update_loan(self, id: int = None, member_id: int = None, book_id: int = None, loan_date: Any = None, return_date: Any = None, is_active: bool = None) -> None:
        """Updates an existing Loan. [mechanical CRUD wrapper]"""
        self._repos['LoanRepository'].update(id=id, member_id=member_id, book_id=book_id, loan_date=loan_date, return_date=return_date, is_active=is_active)
