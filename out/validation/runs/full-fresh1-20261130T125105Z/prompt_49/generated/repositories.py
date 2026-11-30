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



class DepartmentRepository:
    ENTITY = "Department"
    PK = "department_id"

    def __init__(self, store):
        self._store = store


    def create(self, department_name: str = None) -> models.Department:
        """Creates a new Department. [crud:create: name-only: step F never saw this method]"""
        values = {}
        if department_name is not None:
            values['department_name'] = department_name
        unknown = [k for k in values if k not in ['department_id', 'department_name']]
        if unknown:
            raise ValueError(f"cannot create Department from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Department(**record)

    def read_all(self, department_name: str = None) -> list[models.Department]:
        """Lists every Department; optional fields narrow the result. [mechanical contained-name filter]"""
        criteria = []
        if department_name is not None:
            criteria.append(('department_name', 'eq', department_name))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Department(**row) for row in found], models.Department)

    def read_one(self, department_id: int = None) -> models.Department:
        """Reads one Department by its key. [crud:read_one: name-only: step F never saw this method]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', department_id)])
        if not found:
            return None
        record = found[0]
        return models.Department(**record)


class EmployeeRepository:
    ENTITY = "Employee"
    PK = "employee_id"

    def __init__(self, store):
        self._store = store


    def countEmployeesByDepartment(self) -> dict[int, int]:
        """Returns the number of employees assigned to each department. [llm-written by server — review]"""
        department_count = {}
        employees = self._store.select(self.ENTITY, [])
        for emp in employees:
            dept_id = emp.get("department_id")
            if dept_id is not None:
                department_count[dept_id] = department_count.get(dept_id, 0) + 1
        return department_count

    def findEmployeeByDepartment(self, department_id: int = None) -> list[models.Employee]:
        """Retrieves all employees belonging to a specific department by department ID. [mechanical contained-name filter]"""
        criteria = []
        if department_id is not None:
            criteria.append(('department_id', 'eq', department_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Employee(**row) for row in found], models.Employee)

    def findEmployeeByEmail(self, email: str = None) -> models.Employee:
        """Retrieves an employee by their email address. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if email is not None:
            criteria.append(('email', 'eq', email))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        record = found[0]
        return models.Employee(**record)

    def get_employees_by_department_id(self, department_id: int = None) -> list[models.Employee]:
        """Lists the Employee records belonging to one Department. [mechanical contained-name filter]"""
        criteria = []
        if department_id is not None:
            criteria.append(('department_id', 'eq', department_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Employee(**row) for row in found], models.Employee)

    def read_all(self, first_name: str = None, last_name: str = None, email: str = None, department_id: int = None) -> list[models.Employee]:
        """Lists every Employee; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if first_name is not None:
            criteria.append(('first_name', 'eq', first_name))
        if last_name is not None:
            criteria.append(('last_name', 'eq', last_name))
        if email is not None:
            criteria.append(('email', 'eq', email))
        if department_id is not None:
            criteria.append(('department_id', 'eq', department_id))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Employee(**r) for r in found]

    def read_one(self, employee_id: int = None) -> models.Employee:
        """Reads one Employee by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', employee_id)])
        if not found:
            return None
        record = found[0]
        return models.Employee(**record)
