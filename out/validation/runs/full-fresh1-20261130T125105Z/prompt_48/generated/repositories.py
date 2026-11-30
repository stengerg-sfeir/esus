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


    def create(self, title: str = None, author: str = None, genre: str = None, isbn: str = None, publication_year: int = None, available: bool = None) -> models.Book:
        """Creates a new Book. [crud:create: STANDARD_CRUD]"""
        values = {}
        if title is not None:
            values['title'] = title
        if author is not None:
            values['author'] = author
        if genre is not None:
            values['genre'] = genre
        if isbn is not None:
            values['isbn'] = isbn
        if publication_year is not None:
            values['publication_year'] = publication_year
        if available is not None:
            values['available'] = available
        unknown = [k for k in values if k not in ['id', 'title', 'author', 'genre', 'isbn', 'publication_year', 'available']]
        if unknown:
            raise ValueError(f"cannot create Book from {unknown}")
        if values.get('available') is None:
            values['available'] = False
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Book(**record)

    def delete(self, id: int = None, title: str = None, author: str = None, genre: str = None, isbn: str = None, publication_year: int = None, available: bool = None) -> None:
        """Deletes an existing Book. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if title is not None:
            criteria.append(('title', 'eq', title))
        if author is not None:
            criteria.append(('author', 'eq', author))
        if genre is not None:
            criteria.append(('genre', 'eq', genre))
        if isbn is not None:
            criteria.append(('isbn', 'eq', isbn))
        if publication_year is not None:
            criteria.append(('publication_year', 'eq', publication_year))
        if available is not None:
            criteria.append(('available', 'eq', available))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Book delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, title: str = None, author: str = None, genre: str = None, isbn: str = None, publication_year: int = None, available: bool = None) -> list[models.Book]:
        """Lists every Book; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if title is not None:
            criteria.append(('title', 'eq', title))
        if author is not None:
            criteria.append(('author', 'eq', author))
        if genre is not None:
            criteria.append(('genre', 'eq', genre))
        if isbn is not None:
            criteria.append(('isbn', 'eq', isbn))
        if publication_year is not None:
            criteria.append(('publication_year', 'eq', publication_year))
        if available is not None:
            criteria.append(('available', 'eq', available))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Book(**r) for r in found]

    def read_one(self, id: int = None) -> models.Book:
        """Reads one Book by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Book(**record)

    def update(self, id: int = None, title: str = None, author: str = None, genre: str = None, isbn: str = None, publication_year: int = None, available: bool = None) -> models.Book:
        """Updates an existing Book. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Book update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'title', 'author', 'genre', 'isbn', 'publication_year', 'available']:
            patch['id'] = id
        if title is not None and 'title' in ['id', 'title', 'author', 'genre', 'isbn', 'publication_year', 'available']:
            patch['title'] = title
        if author is not None and 'author' in ['id', 'title', 'author', 'genre', 'isbn', 'publication_year', 'available']:
            patch['author'] = author
        if genre is not None and 'genre' in ['id', 'title', 'author', 'genre', 'isbn', 'publication_year', 'available']:
            patch['genre'] = genre
        if isbn is not None and 'isbn' in ['id', 'title', 'author', 'genre', 'isbn', 'publication_year', 'available']:
            patch['isbn'] = isbn
        if publication_year is not None and 'publication_year' in ['id', 'title', 'author', 'genre', 'isbn', 'publication_year', 'available']:
            patch['publication_year'] = publication_year
        if available is not None and 'available' in ['id', 'title', 'author', 'genre', 'isbn', 'publication_year', 'available']:
            patch['available'] = available
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Book(**record)
