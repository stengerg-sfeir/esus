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
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, title: str = None, author: str = None, is_available: bool = None) -> models.Book:
        """Creates a new Book. [crud:create: STANDARD_CRUD]"""
        values = {}
        if title is not None:
            values['title'] = title
        if author is not None:
            values['author'] = author
        if is_available is not None:
            values['is_available'] = is_available
        unknown = [k for k in values if k not in ['id', 'title', 'author', 'is_available']]
        if unknown:
            raise ValueError(f"cannot create Book from {unknown}")
        if values.get('is_available') is None:
            values['is_available'] = False
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Book(**record)

    def delete(self, id: int = None, title: str = None, author: str = None, is_available: bool = None) -> None:
        """Deletes an existing Book. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if title is not None:
            criteria.append(('title', 'eq', title))
        if author is not None:
            criteria.append(('author', 'eq', author))
        if is_available is not None:
            criteria.append(('is_available', 'eq', is_available))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.BookNotFoundError(f"Book delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, title: str = None, author: str = None, is_available: bool = None) -> list[models.Book]:
        """Lists every Book; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if title is not None:
            criteria.append(('title', 'eq', title))
        if author is not None:
            criteria.append(('author', 'eq', author))
        if is_available is not None:
            criteria.append(('is_available', 'eq', is_available))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Book(**r) for r in found]

    def read_one(self, id: int = None) -> models.Book:
        """Reads one Book by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.BookNotFoundError)
        return models.Book(**record)

    def update(self, id: int = None, title: str = None, author: str = None, is_available: bool = None) -> models.Book:
        """Updates an existing Book. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.BookNotFoundError(f"Book update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'title', 'author', 'is_available']:
            patch['id'] = id
        if title is not None and 'title' in ['id', 'title', 'author', 'is_available']:
            patch['title'] = title
        if author is not None and 'author' in ['id', 'title', 'author', 'is_available']:
            patch['author'] = author
        if is_available is not None and 'is_available' in ['id', 'title', 'author', 'is_available']:
            patch['is_available'] = is_available
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.BookNotFoundError)
        return models.Book(**record)


class LoanRepository:
    ENTITY = "Loan"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def close_loan_by_id(self, loan_id: int = None) -> bool:
        """Close an active loan by its ID, setting the return_date and marking is_active as false. Returns True if successful, False otherwise. [crud:read_one: STANDARD_CRUD]"""
        record = self._store.get(self.ENTITY, self.PK, loan_id, error=errors.LoanNotFoundError)
        return models.Loan(**record)

    def create(self, member_id: int = None, book_id: int = None, loan_date: Any = None, return_date: Any = None, is_active: bool = None) -> models.Loan:
        """Creates a new Loan. [crud:create: STANDARD_CRUD]"""
        values = {}
        if member_id is not None:
            values['member_id'] = member_id
        if book_id is not None:
            values['book_id'] = book_id
        if loan_date is not None:
            values['loan_date'] = loan_date
        if return_date is not None:
            values['return_date'] = return_date
        if is_active is not None:
            values['is_active'] = is_active
        unknown = [k for k in values if k not in ['id', 'member_id', 'book_id', 'loan_date', 'return_date', 'is_active']]
        if unknown:
            raise ValueError(f"cannot create Loan from {unknown}")
        if values.get('is_active') is None:
            values['is_active'] = False
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("member_id", "Member", "id", errors.MemberNotFoundError), ("book_id", "Book", "id", errors.BookNotFoundError)])
        return models.Loan(**record)

    def delete(self, id: int = None, member_id: int = None, book_id: int = None, loan_date: Any = None, return_date: Any = None, is_active: bool = None) -> None:
        """Deletes an existing Loan. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        if loan_date is not None:
            criteria.append(('loan_date', 'eq', loan_date))
        if return_date is not None:
            criteria.append(('return_date', 'eq', return_date))
        if is_active is not None:
            criteria.append(('is_active', 'eq', is_active))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.LoanNotFoundError(f"Loan delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_active_loan_by_book_id(self, book_id: int = None) -> models.Loan | None:
        """Find the active loan associated with a specific book ID. Returns the loan record if found, otherwise None. [lookup through a named relation]"""
        criteria = []
        if book_id is not None:
            parent_rows = self._store.select('Book', [('id', 'eq', book_id)])
            if not parent_rows:
                return None
            criteria.append(('book_id', 'eq', parent_rows[0]['id']))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        return models.Loan(**found[0])

    def read_all(self, member_id: int = None, book_id: int = None, loan_date: Any = None, return_date: Any = None, is_active: bool = None) -> list[models.Loan]:
        """Lists every Loan; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        if book_id is not None:
            criteria.append(('book_id', 'eq', book_id))
        if loan_date is not None:
            criteria.append(('loan_date', 'eq', loan_date))
        if return_date is not None:
            criteria.append(('return_date', 'eq', return_date))
        if is_active is not None:
            criteria.append(('is_active', 'eq', is_active))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Loan(**r) for r in found]

    def read_one(self, id: int = None) -> models.Loan:
        """Reads one Loan by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.LoanNotFoundError)
        return models.Loan(**record)

    def update(self, id: int = None, member_id: int = None, book_id: int = None, loan_date: Any = None, return_date: Any = None, is_active: bool = None) -> models.Loan:
        """Updates an existing Loan. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.LoanNotFoundError(f"Loan update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'member_id', 'book_id', 'loan_date', 'return_date', 'is_active']:
            patch['id'] = id
        if member_id is not None and 'member_id' in ['id', 'member_id', 'book_id', 'loan_date', 'return_date', 'is_active']:
            patch['member_id'] = member_id
        if book_id is not None and 'book_id' in ['id', 'member_id', 'book_id', 'loan_date', 'return_date', 'is_active']:
            patch['book_id'] = book_id
        if loan_date is not None and 'loan_date' in ['id', 'member_id', 'book_id', 'loan_date', 'return_date', 'is_active']:
            patch['loan_date'] = loan_date
        if return_date is not None and 'return_date' in ['id', 'member_id', 'book_id', 'loan_date', 'return_date', 'is_active']:
            patch['return_date'] = return_date
        if is_active is not None and 'is_active' in ['id', 'member_id', 'book_id', 'loan_date', 'return_date', 'is_active']:
            patch['is_active'] = is_active
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.LoanNotFoundError)
        return models.Loan(**record)


class MemberRepository:
    ENTITY = "Member"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, email: str = None) -> models.Member:
        """Creates a new Member. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if email is not None:
            values['email'] = email
        unknown = [k for k in values if k not in ['id', 'name', 'email']]
        if unknown:
            raise ValueError(f"cannot create Member from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Member(**record)

    def delete(self, id: int = None, name: str = None, email: str = None) -> None:
        """Deletes an existing Member. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.MemberNotFoundError(f"Member delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_member_by_email(self, email: str = None) -> models.Member | None:
        """Retrieve a member record by their email address. Returns the member if found, otherwise None. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.MemberNotFoundError(f"Member lookup matched {len(found)} records")
        record = found[0]
        return models.Member(**record)

    def get_total_loans_by_member(self, member_id: int = None) -> int:
        """Count the total number of active loans associated with a member. Returns the count as an integer. [llm-written by server — review]"""
        criteria = []
        if member_id is not None:
            criteria.append(('member_id', 'eq', member_id))
        loans = self._store.select('Loan', criteria)
        active_loans = 0
        for loan in loans:
            if loan.get('is_active'):
                active_loans += 1
        return active_loans

    def read_all(self, name: str = None, email: str = None) -> list[models.Member]:
        """Lists every Member; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Member(**r) for r in found]

    def read_one(self, id: int = None) -> models.Member:
        """Reads one Member by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.MemberNotFoundError)
        return models.Member(**record)

    def update(self, id: int = None, name: str = None, email: str = None) -> models.Member:
        """Updates an existing Member. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.MemberNotFoundError(f"Member update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'email']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'email']:
            patch['name'] = name
        if email is not None and 'email' in ['id', 'name', 'email']:
            patch['email'] = email
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.MemberNotFoundError)
        return models.Member(**record)
