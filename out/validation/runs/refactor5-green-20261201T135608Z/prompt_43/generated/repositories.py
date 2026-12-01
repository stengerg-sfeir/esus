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



class ProjectRepository:
    ENTITY = "Project"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, description: str = None, created_at: Any = None, updated_at: Any = None) -> models.Project:
        """Creates a new Project. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if description is not None:
            values['description'] = description
        if created_at is not None:
            values['created_at'] = created_at
        if updated_at is not None:
            values['updated_at'] = updated_at
        unknown = [k for k in values if k not in ['id', 'name', 'description', 'created_at', 'updated_at']]
        if unknown:
            raise ValueError(f"cannot create Project from {unknown}")
        if values.get('created_at') is None:
            values['created_at'] = datetime.datetime.now()
        if values.get('updated_at') is None:
            values['updated_at'] = datetime.datetime.now()
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Project(**record)

    def delete(self, id: int = None, name: str = None, description: str = None, created_at: Any = None, updated_at: Any = None) -> None:
        """Deletes an existing Project. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        if updated_at is not None:
            criteria.append(('updated_at', 'eq', updated_at))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Project delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, name: str = None, description: str = None, created_at: Any = None, updated_at: Any = None) -> list[models.Project]:
        """Lists every Project; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        if updated_at is not None:
            criteria.append(('updated_at', 'eq', updated_at))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Project(**r) for r in found]

    def read_one(self, id: int = None) -> models.Project:
        """Reads one Project by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Project(**record)

    def update(self, id: int = None, name: str = None, description: str = None, created_at: Any = None, updated_at: Any = None) -> models.Project:
        """Updates an existing Project. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Project update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'description', 'created_at', 'updated_at']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'description', 'created_at', 'updated_at']:
            patch['name'] = name
        if description is not None and 'description' in ['id', 'name', 'description', 'created_at', 'updated_at']:
            patch['description'] = description
        if created_at is not None and 'created_at' in ['id', 'name', 'description', 'created_at', 'updated_at']:
            patch['created_at'] = created_at
        if updated_at is not None and 'updated_at' in ['id', 'name', 'description', 'created_at', 'updated_at']:
            patch['updated_at'] = updated_at
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Project(**record)


class TaskRepository:
    ENTITY = "Task"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, title: str = None, description: str = None, priority: str = None, status: str = None, project_id: int = None, created_at: Any = None, updated_at: Any = None) -> models.Task:
        """Creates a new Task. [crud:create: STANDARD_CRUD]"""
        values = {}
        if title is not None:
            values['title'] = title
        if description is not None:
            values['description'] = description
        if priority is not None:
            values['priority'] = priority
        if status is not None:
            values['status'] = status
        if project_id is not None:
            values['project_id'] = project_id
        if created_at is not None:
            values['created_at'] = created_at
        if updated_at is not None:
            values['updated_at'] = updated_at
        unknown = [k for k in values if k not in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']]
        if unknown:
            raise ValueError(f"cannot create Task from {unknown}")
        if values.get('created_at') is None:
            values['created_at'] = datetime.datetime.now()
        if values.get('updated_at') is None:
            values['updated_at'] = datetime.datetime.now()
        if values.get('status') is None:
            values['status'] = 'pending'
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("project_id", "Project", "id", None)])
        return models.Task(**record)

    def delete(self, id: int = None, title: str = None, description: str = None, priority: str = None, status: str = None, project_id: int = None, created_at: Any = None, updated_at: Any = None) -> None:
        """Deletes an existing Task. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if title is not None:
            criteria.append(('title', 'eq', title))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if priority is not None:
            criteria.append(('priority', 'eq', priority))
        if status is not None:
            criteria.append(('status', 'eq', status))
        if project_id is not None:
            criteria.append(('project_id', 'eq', project_id))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        if updated_at is not None:
            criteria.append(('updated_at', 'eq', updated_at))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Task delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def findTasksByProjectAndPriority(self, project_id: int = None, priority: PriorityEnum = None) -> list[models.Task]:
        """Retrieve all tasks belonging to a specific project with a given priority level. [crud:filter: FILTER_BY_FIELD]"""
        criteria = []
        if project_id is not None:
            criteria.append(('project_id', 'eq', project_id))
        if priority is not None:
            criteria.append(('priority', 'eq', priority))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Task(**r) for r in found]

    def findTasksByProjectAndStatus(self, project_id: int = None, status: StatusEnum = None) -> list[models.Task]:
        """Retrieve all tasks belonging to a specific project with a given status. [crud:filter: FILTER_BY_FIELD]"""
        criteria = []
        if project_id is not None:
            criteria.append(('project_id', 'eq', project_id))
        if status is not None:
            criteria.append(('status', 'eq', status))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Task(**r) for r in found]

    def read_all(self, title: str = None, description: str = None, priority: str = None, status: str = None, project_id: int = None, created_at: Any = None, updated_at: Any = None) -> list[models.Task]:
        """Lists every Task; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if title is not None:
            criteria.append(('title', 'eq', title))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if priority is not None:
            criteria.append(('priority', 'eq', priority))
        if status is not None:
            criteria.append(('status', 'eq', status))
        if project_id is not None:
            criteria.append(('project_id', 'eq', project_id))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        if updated_at is not None:
            criteria.append(('updated_at', 'eq', updated_at))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Task(**r) for r in found]

    def read_one(self, id: int = None) -> models.Task:
        """Reads one Task by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Task(**record)

    def update(self, id: int = None, title: str = None, description: str = None, priority: str = None, status: str = None, project_id: int = None, created_at: Any = None, updated_at: Any = None) -> models.Task:
        """Updates an existing Task. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Task update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']:
            patch['id'] = id
        if title is not None and 'title' in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']:
            patch['title'] = title
        if description is not None and 'description' in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']:
            patch['description'] = description
        if priority is not None and 'priority' in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']:
            patch['priority'] = priority
        if status is not None and 'status' in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']:
            patch['status'] = status
        if project_id is not None and 'project_id' in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']:
            patch['project_id'] = project_id
        if created_at is not None and 'created_at' in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']:
            patch['created_at'] = created_at
        if updated_at is not None and 'updated_at' in ['id', 'title', 'description', 'priority', 'status', 'project_id', 'created_at', 'updated_at']:
            patch['updated_at'] = updated_at
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Task(**record)


class UserRepository:
    ENTITY = "User"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def countActiveUsers(self) -> int:
        """Count the number of active users in the system. [llm-written by server — review]"""
        active_users = 0
        for user in self._store.select(self.ENTITY, []):
            record = user
            if record.get("created_at") is not None:
                # Check if created_at is in the past (active users are those created in the past)
                # Normalize to string and compare
                created_date_str = str(record.get("created_at"))[:10]
                today = datetime.datetime.now().strftime("%Y-%m-%d")
                if created_date_str <= today:
                    active_users += 1
        return active_users

    def create(self, email: str = None, name: str = None, created_at: Any = None) -> models.User:
        """Creates a new User. [crud:create: STANDARD_CRUD]"""
        values = {}
        if email is not None:
            values['email'] = email
        if name is not None:
            values['name'] = name
        if created_at is not None:
            values['created_at'] = created_at
        unknown = [k for k in values if k not in ['id', 'email', 'name', 'created_at']]
        if unknown:
            raise ValueError(f"cannot create User from {unknown}")
        if values.get('created_at') is None:
            values['created_at'] = datetime.datetime.now()
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.User(**record)

    def delete(self, id: int = None, email: str = None, name: str = None, created_at: Any = None) -> None:
        """Deletes an existing User. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"User delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def findUsersByEmail(self, email: str = None) -> models.User:
        """Retrieve a user by their email address. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.User(**record)

    def read_all(self, email: str = None, name: str = None, created_at: Any = None) -> list[models.User]:
        """Lists every User; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if created_at is not None:
            criteria.append(('created_at', 'eq', created_at))
        found = self._store.select(self.ENTITY, criteria)
        return [models.User(**r) for r in found]

    def read_one(self, id: int = None) -> models.User:
        """Reads one User by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.User(**record)

    def update(self, id: int = None, email: str = None, name: str = None, created_at: Any = None) -> models.User:
        """Updates an existing User. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"User update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'email', 'name', 'created_at']:
            patch['id'] = id
        if email is not None and 'email' in ['id', 'email', 'name', 'created_at']:
            patch['email'] = email
        if name is not None and 'name' in ['id', 'email', 'name', 'created_at']:
            patch['name'] = name
        if created_at is not None and 'created_at' in ['id', 'email', 'name', 'created_at']:
            patch['created_at'] = created_at
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.User(**record)
