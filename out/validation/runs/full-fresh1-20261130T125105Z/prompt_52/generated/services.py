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



class BookAvailabilityService:

    def __init__(self, repos):
        self._repos = repos


    def is_book_available(self, book_id: int = None) -> bool:
        """Checks if a book is currently available for borrowing. [gap NO_PATTERN_IN_DOMAIN: AGGREGATE_BY_FK_AND_DATE refused (AGGREGATE_BY_FK_AND_DATE returns mapping/scalar, but this method returns boolean (bool))]"""
        raise NotImplementedError(
            "BookAvailabilityService.is_book_available: gap NO_PATTERN_IN_DOMAIN: AGGREGATE_BY_FK_AND_DATE refused (AGGREGATE_BY_FK_AND_DATE returns mapping/scalar, but this method returns boolean (bool))")


class BorrowingService:

    def __init__(self, repos):
        self._repos = repos


    def return_book(self, borrowRecordId: int = None) -> None:
        """Returns a borrowed book, marking it as available again and updating the borrow record's return date. [mechanical return]"""
        record = self._repos['BorrowRecordRepository'].read_one(borrowRecordId)
        if record is None:
            raise errors.BorrowRecordNotFoundException
        self._repos['BorrowRecordRepository'].update(borrow_id=record.borrow_id, return_date=datetime.datetime.now())
        self._repos['BookRepository'].update(book_id=record.book_id, available_status=True)
        return
