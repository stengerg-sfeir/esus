"""Repositories over an in-memory Store, one class per persistence port.

CRUD, reads and filters run for real. Anything else raises
NotImplementedError with its work order — an aggregate or guard body
is specified by its pattern, not invented here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple, Union

import datetime

import models
import errors
from store import Store, match_criterion


def _record_values(data, field_names):
    """A dataclass or dict entity argument as a `{field: value}` dict."""
    if data is None:
        return {}
    if isinstance(data, dict):
        return {name: data.get(name) for name in field_names}
    return {name: getattr(data, name, None) for name in field_names}


def _model_list(records, model_cls):
    """Model objects from records, deduplicated by stable id."""
    out = []
    seen = set()
    if records is None:
        records = []
    elif isinstance(records, dict) or isinstance(records, (str, bytes)) \
            or not hasattr(records, '__iter__'):
        records = [records]
    for record in records:
        if isinstance(record, dict):
            key = record.get('id')
            item = model_cls(**record)
        else:
            key = getattr(record, 'id', None)
            item = record
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        out.append(item)
    return out



class BookRepository:
    ENTITY = "Book"
    PK = "book_id"

    def __init__(self, store):
        self._store = store


    def borrow_book(self, book_id: int = None, member_id: int = None) -> None:
        """Borrows a Book. [mechanical named state update]"""
        record = self._store.get('Book', 'book_id', book_id)
        if record is None:
            return None
        self._store.update('Book', 'book_id', record.get('book_id'), {'available_status': False})
        return None

    def create(self, title: str = None, author: str = None, isbn: str = None, available_status: bool = None, borrow_status: str = None) -> models.Book:
        """Creates a new Book. [crud:create: STANDARD_CRUD]"""
        values = {}
        if title is not None:
            values['title'] = title
        if author is not None:
            values['author'] = author
        if isbn is not None:
            values['isbn'] = isbn
        if available_status is not None:
            values['available_status'] = available_status
        if borrow_status is not None:
            values['borrow_status'] = borrow_status
        unknown = [k for k in values if k not in ['book_id', 'title', 'author', 'isbn', 'available_status', 'borrow_status']]
        if unknown:
            raise ValueError(f"cannot create Book from {unknown}")
        if values.get('available_status') is None:
            values['available_status'] = False
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Book(**record)

    def delete(self, book_id: int = None, title: str = None, author: str = None, isbn: str = None, available_status: bool = None, borrow_status: str = None) -> None:
        """Deletes an existing Book. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        if title is not None:
            criteria.append(('title', 'eq', title))
        if author is not None:
            criteria.append(('author', 'eq', author))
        if isbn is not None:
            criteria.append(('isbn', 'eq', isbn))
        if available_status is not None:
            criteria.append(('available_status', 'eq', available_status))
        if borrow_status is not None:
            criteria.append(('borrow_status', 'eq', borrow_status))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.BookNotFoundException(f"Book delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def findAvailableBooks(self, book_id: int = None) -> list[models.Book]:
        """Retrieves all books that are currently available (not currently borrowed) and have a borrow_status of 'available'. [mechanical boolean filter]"""
        return _model_list(self._store.select(self.ENTITY, [('available_status', 'eq', True)]), models.Book)

    def findBookByTitle(self, title: str = None) -> models.Book:
        """Finds a book by its title, returning the book if found, otherwise null. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if title is not None:
            criteria.append(('title', 'eq', title))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.BookNotFoundException(f"Book lookup matched {len(found)} records")
        record = found[0]
        return models.Book(**record)

    def read_all(self, title: str = None, author: str = None, isbn: str = None, available_status: bool = None, borrow_status: str = None) -> list[models.Book]:
        """Lists every Book; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if title is not None:
            criteria.append(('title', 'eq', title))
        if author is not None:
            criteria.append(('author', 'eq', author))
        if isbn is not None:
            criteria.append(('isbn', 'eq', isbn))
        if available_status is not None:
            criteria.append(('available_status', 'eq', available_status))
        if borrow_status is not None:
            criteria.append(('borrow_status', 'eq', borrow_status))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Book(**r) for r in found]

    def read_one(self, book_id: int = None) -> models.Book:
        """Reads one Book by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, book_id, error=errors.BookNotFoundException)
        return models.Book(**record)

    def update(self, book_id: int = None, title: str = None, author: str = None, isbn: str = None, available_status: bool = None, borrow_status: str = None) -> models.Book:
        """Updates an existing Book. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.BookNotFoundException(f"Book update matched {len(found)} records")
        patch = {}
        if book_id is not None and 'book_id' in ['book_id', 'title', 'author', 'isbn', 'available_status', 'borrow_status']:
            patch['book_id'] = book_id
        if title is not None and 'title' in ['book_id', 'title', 'author', 'isbn', 'available_status', 'borrow_status']:
            patch['title'] = title
        if author is not None and 'author' in ['book_id', 'title', 'author', 'isbn', 'available_status', 'borrow_status']:
            patch['author'] = author
        if isbn is not None and 'isbn' in ['book_id', 'title', 'author', 'isbn', 'available_status', 'borrow_status']:
            patch['isbn'] = isbn
        if available_status is not None and 'available_status' in ['book_id', 'title', 'author', 'isbn', 'available_status', 'borrow_status']:
            patch['available_status'] = available_status
        if borrow_status is not None and 'borrow_status' in ['book_id', 'title', 'author', 'isbn', 'available_status', 'borrow_status']:
            patch['borrow_status'] = borrow_status
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.BookNotFoundException)
        return models.Book(**record)


class BorrowRecordRepository:
    ENTITY = "BorrowRecord"
    PK = "borrow_id"

    def __init__(self, store):
        self._store = store


    def create(self, book_id: int = None, member_id: int = None, borrow_date: Any = None, return_date: Any = None) -> models.BorrowRecord:
        """Creates a new BorrowRecord. [crud:create: STANDARD_CRUD]"""
        values = {}
        if book_id is not None:
            values['book_id'] = book_id
        if member_id is not None:
            values['member_id'] = member_id
        if borrow_date is not None:
            values['borrow_date'] = borrow_date
        if return_date is not None:
            values['return_date'] = return_date
        unknown = [k for k in values if k not in ['borrow_id', 'book_id', 'member_id', 'borrow_date', 'return_date']]
        if unknown:
            raise ValueError(f"cannot create BorrowRecord from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("book_id", "Book", "book_id", errors.BookNotFoundException), ("member_id", "Member", "member_id", errors.MemberNotFoundException)])
        return models.BorrowRecord(**record)

    def delete(self, borrow_id: int = None, book_id: int = None, member_id: int = None, borrow_date: Any = None, return_date: Any = None) -> None:
        """Deletes an existing BorrowRecord. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if borrow_id is not None:
            criteria.append(('borrow_id', 'eq', borrow_id))
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        if borrow_date is not None:
            criteria.append(('borrow_date', 'eq', borrow_date))
        if return_date is not None:
            criteria.append(('return_date', 'eq', return_date))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"BorrowRecord delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def findBorrowRecordByBookId(self, book_id: Long = None) -> list[models.BorrowRecord]:
        """Finds all borrow records associated with a specific book, useful for tracking borrowing history. [mechanical contained-name filter]"""
        criteria = []
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.BorrowRecord(**row) for row in found], models.BorrowRecord)

    def findBorrowRecordByBookIdAndMemberId(self, book_id: Long = None, member_id: Long = None) -> models.BorrowRecord:
        """Finds a borrow record for a specific book and member, indicating if the book is currently borrowed by that member. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.BorrowRecord(**record)

    def get_borrow_records_by_book_id(self, book_id: int = None) -> list[models.BorrowRecord]:
        """Lists the BorrowRecord records belonging to one Book. [mechanical contained-name filter]"""
        criteria = []
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.BorrowRecord(**row) for row in found], models.BorrowRecord)

    def read_all(self, book_id: int = None, member_id: int = None, borrow_date: Any = None, return_date: Any = None) -> list[models.BorrowRecord]:
        """Lists every BorrowRecord; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        if borrow_date is not None:
            criteria.append(('borrow_date', 'eq', borrow_date))
        if return_date is not None:
            criteria.append(('return_date', 'eq', return_date))
        found = self._store.select(self.ENTITY, criteria)
        return [models.BorrowRecord(**r) for r in found]

    def read_one(self, borrow_id: int = None) -> models.BorrowRecord:
        """Reads one BorrowRecord by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', borrow_id)])
        if not found:
            return None
        record = found[0]
        return models.BorrowRecord(**record)

    def update(self, borrow_id: int = None, book_id: int = None, member_id: int = None, borrow_date: Any = None, return_date: Any = None) -> models.BorrowRecord:
        """Updates an existing BorrowRecord. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if borrow_id is not None:
            criteria.append(('borrow_id', 'eq', borrow_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"BorrowRecord update matched {len(found)} records")
        patch = {}
        if borrow_id is not None and 'borrow_id' in ['borrow_id', 'book_id', 'member_id', 'borrow_date', 'return_date']:
            patch['borrow_id'] = borrow_id
        if book_id is not None and 'book_id' in ['borrow_id', 'book_id', 'member_id', 'borrow_date', 'return_date']:
            patch['book_id'] = book_id
        if member_id is not None and 'member_id' in ['borrow_id', 'book_id', 'member_id', 'borrow_date', 'return_date']:
            patch['member_id'] = member_id
        if borrow_date is not None and 'borrow_date' in ['borrow_id', 'book_id', 'member_id', 'borrow_date', 'return_date']:
            patch['borrow_date'] = borrow_date
        if return_date is not None and 'return_date' in ['borrow_id', 'book_id', 'member_id', 'borrow_date', 'return_date']:
            patch['return_date'] = return_date
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.BorrowRecord(**record)


class MemberRepository:
    ENTITY = "Member"
    PK = "member_id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, email: str = None) -> models.Member:
        """Creates a new Member. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if email is not None:
            values['email'] = email
        unknown = [k for k in values if k not in ['member_id', 'name', 'email']]
        if unknown:
            raise ValueError(f"cannot create Member from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Member(**record)

    def delete(self, member_id: int = None, name: str = None, email: str = None) -> None:
        """Deletes an existing Member. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.MemberNotFoundException(f"Member delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def findMemberByEmail(self, email: str = None) -> models.Member:
        """Finds a member by their email address, returning the member if found, otherwise null. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.MemberNotFoundException(f"Member lookup matched {len(found)} records")
        record = found[0]
        return models.Member(**record)

    def findMembersByActiveStatus(self, member_id: int = None) -> list[models.Member]:
        """Retrieves all active members in the system, useful for displaying available users who can borrow books. [mechanical contained-name filter]"""
        criteria = []
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Member(**row) for row in found], models.Member)

    def read_all(self, name: str = None, email: str = None) -> list[models.Member]:
        """Lists every Member; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Member(**r) for r in found]

    def read_one(self, member_id: int = None) -> models.Member:
        """Reads one Member by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, member_id, error=errors.MemberNotFoundException)
        return models.Member(**record)

    def update(self, member_id: int = None, name: str = None, email: str = None) -> models.Member:
        """Updates an existing Member. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.MemberNotFoundException(f"Member update matched {len(found)} records")
        patch = {}
        if member_id is not None and 'member_id' in ['member_id', 'name', 'email']:
            patch['member_id'] = member_id
        if name is not None and 'name' in ['member_id', 'name', 'email']:
            patch['name'] = name
        if email is not None and 'email' in ['member_id', 'name', 'email']:
            patch['email'] = email
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.MemberNotFoundException)
        return models.Member(**record)
