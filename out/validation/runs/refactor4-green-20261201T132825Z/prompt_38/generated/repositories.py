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



class DocumentRepository:
    ENTITY = "Document"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, title: str = None, content: str = None, owner_user_id: int = None, created_at: Any = None, user_id: int = None) -> models.Document:
        """Creates a new Document. [crud:create: STANDARD_CRUD]"""
        values = {}
        if title is not None:
            values['title'] = title
        if content is not None:
            values['content'] = content
        if owner_user_id is not None:
            values['owner_user_id'] = owner_user_id
        if created_at is not None:
            values['created_at'] = created_at
        if user_id is not None:
            values['user_id'] = user_id
        unknown = [k for k in values if k not in ['id', 'title', 'content', 'owner_user_id', 'created_at', 'user_id']]
        if unknown:
            raise ValueError(f"cannot create Document from {unknown}")
        if values.get('created_at') is None:
            values['created_at'] = datetime.datetime.now()
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("owner_user_id", "User", "id", errors.UserNotFoundError), ("user_id", "User", "id", errors.UserNotFoundError)])
        return models.Document(**record)

    def delete(self, id: int = None, title: str = None, content: str = None, owner_user_id: int = None, created_at: Any = None) -> None:
        """Deletes an existing Document. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if title is not None:
            criteria.append(('title', 'eq', title))
        if content is not None:
            criteria.append(('content', 'eq', content))
        if owner_user_id is not None:
            criteria.append(('owner_user_id', 'eq', owner_user_id))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.DocumentNotFoundError(f"Document delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_document_by_owner_and_id(self, owner_user_id: int = None, document_id: int = None) -> models.Document | None:
        """Retrieve a document by the owner user ID and document ID. Used to enforce access control where only the owner can access their documents. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if owner_user_id is not None:
            criteria.append(('owner_user_id', 'eq', owner_user_id))
        if document_id is not None:
            criteria.append(('id', 'eq', document_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.DocumentNotFoundError(f"Document lookup matched {len(found)} records")
        record = found[0]
        return models.Document(**record)

    def get_documents_for_user(self, user_id: int = None) -> list[models.Document]:
        """Retrieve all documents owned by a specific user. Used to list documents accessible to a logged-in user. [mechanical contained-name filter]"""
        criteria = []
        if user_id is not None:
            criteria.append(('user_id', 'eq', user_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Document(**row) for row in found], models.Document)

    def read_all(self, title: str = None, content: str = None, owner_user_id: int = None, created_at: Any = None) -> list[models.Document]:
        """Lists every Document; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if title is not None:
            criteria.append(('title', 'eq', title))
        if content is not None:
            criteria.append(('content', 'eq', content))
        if owner_user_id is not None:
            criteria.append(('owner_user_id', 'eq', owner_user_id))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Document(**r) for r in found]

    def read_one(self, id: int = None) -> models.Document:
        """Reads one Document by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.DocumentNotFoundError)
        return models.Document(**record)

    def update(self, id: int = None, title: str = None, content: str = None, owner_user_id: int = None, created_at: Any = None) -> models.Document:
        """Updates an existing Document. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.DocumentNotFoundError(f"Document update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'title', 'content', 'owner_user_id', 'created_at', 'user_id']:
            patch['id'] = id
        if title is not None and 'title' in ['id', 'title', 'content', 'owner_user_id', 'created_at', 'user_id']:
            patch['title'] = title
        if content is not None and 'content' in ['id', 'title', 'content', 'owner_user_id', 'created_at', 'user_id']:
            patch['content'] = content
        if owner_user_id is not None and 'owner_user_id' in ['id', 'title', 'content', 'owner_user_id', 'created_at', 'user_id']:
            patch['owner_user_id'] = owner_user_id
        if created_at is not None and 'created_at' in ['id', 'title', 'content', 'owner_user_id', 'created_at', 'user_id']:
            patch['created_at'] = created_at
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.DocumentNotFoundError)
        return models.Document(**record)


class UserRepository:
    ENTITY = "User"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, password_hash: str = None, email: str = None, created_at: Any = None) -> models.User:
        """Creates a new User. [crud:create: STANDARD_CRUD]"""
        values = {}
        if password_hash is not None:
            values['password_hash'] = password_hash
        if email is not None:
            values['email'] = email
        if created_at is not None:
            values['created_at'] = created_at
        unknown = [k for k in values if k not in ['id', 'password_hash', 'email', 'created_at']]
        if unknown:
            raise ValueError(f"cannot create User from {unknown}")
        if values.get('created_at') is None:
            values['created_at'] = datetime.datetime.now()
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.User(**record)

    def delete(self, id: int = None, password_hash: str = None, email: str = None, created_at: Any = None) -> None:
        """Deletes an existing User. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if password_hash is not None:
            criteria.append(('password_hash', 'eq', password_hash))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.UserNotFoundError(f"User delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def find_user_by_email(self, email: str = None) -> models.User | None:
        """Retrieve a user by their email address. Used during authentication to verify user credentials. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.UserNotFoundError(f"User lookup matched {len(found)} records")
        record = found[0]
        return models.User(**record)

    def find_user_by_id(self, user_id: int = None) -> models.User | None:
        """Retrieve a user by their user ID. Used to get user details after authentication. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, user_id, error=errors.UserNotFoundError)
        return models.User(**record)

    def read_all(self, password_hash: str = None, email: str = None, created_at: Any = None) -> list[models.User]:
        """Lists every User; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if password_hash is not None:
            criteria.append(('password_hash', 'eq', password_hash))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        found = self._store.select(self.ENTITY, criteria)
        return [models.User(**r) for r in found]

    def read_one(self, id: int = None) -> models.User:
        """Reads one User by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.UserNotFoundError)
        return models.User(**record)

    def update(self, id: int = None, password_hash: str = None, email: str = None, created_at: Any = None) -> models.User:
        """Updates an existing User. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.UserNotFoundError(f"User update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'password_hash', 'email', 'created_at']:
            patch['id'] = id
        if password_hash is not None and 'password_hash' in ['id', 'password_hash', 'email', 'created_at']:
            patch['password_hash'] = password_hash
        if email is not None and 'email' in ['id', 'password_hash', 'email', 'created_at']:
            patch['email'] = email
        if created_at is not None and 'created_at' in ['id', 'password_hash', 'email', 'created_at']:
            patch['created_at'] = created_at
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.UserNotFoundError)
        return models.User(**record)
