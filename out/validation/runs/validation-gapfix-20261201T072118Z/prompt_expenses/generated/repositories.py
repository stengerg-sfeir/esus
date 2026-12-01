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



class BudgetRepository:
    ENTITY = "Budget"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def check_budget_exceeded(self, category_id: int = None, month: str = None) -> bool:
        """Checks if a given category's budget has been exceeded for a specific month by comparing total expenses to the amount_limit_cents. [BUDGET_OVERFLOW_GUARD via answered slots: limit_field=amount_limit_cents, target_field=amount_cents, date_field=expense_date, spend_entity=Expense]"""
        if not (month):
            raise ValueError("budget check needs a month scope: an empty month matches every record")
        budgets = self._store.select(self.ENTITY, [])
        match = [record for record in budgets
                    if record.get('category_id') == category_id
                    if record.get('month') == month
        ]
        if not match:
            return False  # no budget record: no limit to exceed
        limit = match[0].get('amount_limit_cents')
        spent = 0
        for record in self._store.select('Expense', []):
            if record.get('category_id') != category_id:
                continue
            if not str(record.get('expense_date') or '').startswith(month):
                continue
            spent += record.get('amount_cents') or 0
        return spent > limit if limit is not None else False

    def create(self, category_id: int = None, month: str = None, amount_limit_cents: int = None) -> models.Budget:
        """Creates a new Budget. [crud:create: STANDARD_CRUD]"""
        values = {}
        if category_id is not None:
            values['category_id'] = category_id
        if month is not None:
            values['month'] = month
        if amount_limit_cents is not None:
            values['amount_limit_cents'] = amount_limit_cents
        unknown = [k for k in values if k not in ['id', 'category_id', 'month', 'amount_limit_cents']]
        if unknown:
            raise ValueError(f"cannot create Budget from {unknown}")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("category_id", "Category", "id", errors.CategoryNotFoundError)])
        return models.Budget(**record)

    def delete(self, id: int = None, category_id: int = None, month: str = None, amount_limit_cents: int = None) -> None:
        """Deletes an existing Budget. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if category_id is not None:
            criteria.append(('category_id', 'eq', category_id))
        if month is not None:
            criteria.append(('month', 'eq', month))
        if amount_limit_cents is not None:
            criteria.append(('amount_limit_cents', 'eq', amount_limit_cents))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Budget delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_budget_by_category_and_month(self, category_id: int = None, month: str = None) -> Optional[models.Budget]:
        """Retrieves a budget record by category_id and month (e.g., '2024-01'). Returns None if not found. [lookup through a named relation]"""
        criteria = []
        if category_id is not None:
            parent_rows = self._store.select('Category', [('id', 'eq', category_id)])
            if not parent_rows:
                return None
            criteria.append(('category_id', 'eq', parent_rows[0]['id']))
        if month is not None:
            criteria.append(('month', 'eq', month))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return None
        return models.Budget(**found[0])

    def get_budgets_by_category(self, category_id: int = None) -> List[models.Budget]:
        """Returns all budgets for a specific category across all months. [mechanical contained-name filter]"""
        criteria = []
        if category_id is not None:
            criteria.append(('category_id', 'eq', category_id))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Budget(**row) for row in found], models.Budget)

    def get_budgets_by_month(self, month: str = None) -> List[models.Budget]:
        """Returns all budgets for a specific month across all categories. [mechanical contained-name filter]"""
        criteria = []
        if month is not None:
            criteria.append(('month', 'eq', month))
        found = self._store.select(self.ENTITY, criteria)
        return _model_list([models.Budget(**row) for row in found], models.Budget)

    def read_all(self, category_id: int = None, month: str = None, amount_limit_cents: int = None) -> list[models.Budget]:
        """Lists every Budget; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if category_id is not None:
            criteria.append(('category_id', 'eq', category_id))
        if month is not None:
            criteria.append(('month', 'eq', month))
        if amount_limit_cents is not None:
            criteria.append(('amount_limit_cents', 'eq', amount_limit_cents))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Budget(**r) for r in found]

    def read_one(self, id: int = None) -> models.Budget:
        """Reads one Budget by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Budget(**record)

    def update(self, id: int = None, category_id: int = None, month: str = None, amount_limit_cents: int = None) -> models.Budget:
        """Updates an existing Budget. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if category_id is not None:
            criteria.append(('category_id', 'eq', category_id))
        if month is not None:
            criteria.append(('month', 'eq', month))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Budget update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'category_id', 'month', 'amount_limit_cents']:
            patch['id'] = id
        if category_id is not None and 'category_id' in ['id', 'category_id', 'month', 'amount_limit_cents']:
            patch['category_id'] = category_id
        if month is not None and 'month' in ['id', 'category_id', 'month', 'amount_limit_cents']:
            patch['month'] = month
        if amount_limit_cents is not None and 'amount_limit_cents' in ['id', 'category_id', 'month', 'amount_limit_cents']:
            patch['amount_limit_cents'] = amount_limit_cents
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Budget(**record)


class CategoryRepository:
    ENTITY = "Category"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, description: str = None, monthly_budget: int = None, icon: str = None) -> models.Category:
        """Creates a new Category. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if description is not None:
            values['description'] = description
        if monthly_budget is not None:
            values['monthly_budget'] = monthly_budget
        if icon is not None:
            values['icon'] = icon
        unknown = [k for k in values if k not in ['id', 'name', 'description', 'monthly_budget', 'icon']]
        if unknown:
            raise ValueError(f"cannot create Category from {unknown}")
        for unique_field in ['name']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"Category with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.Category(**record)

    def delete(self, id: int = None, name: str = None, description: str = None, monthly_budget: int = None, icon: str = None) -> None:
        """Deletes an existing Category. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if monthly_budget is not None:
            criteria.append(('monthly_budget', 'eq', monthly_budget))
        if icon is not None:
            criteria.append(('icon', 'eq', icon))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.CategoryNotFoundError(f"Category delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_category_by_id(self, category_id: int = None) -> Optional[models.Category]:
        """Retrieves a category by its ID. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, category_id, error=errors.CategoryNotFoundError)
        return models.Category(**record)

    def get_category_by_name(self, name: str = None) -> Optional[models.Category]:
        """Retrieves a category by its name (case-sensitive). Returns None if not found. [crud:read_one: READ_ONE_BY_ID]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.CategoryNotFoundError(f"Category lookup matched {len(found)} records")
        record = found[0]
        return models.Category(**record)

    def read_all(self, name: str = None, description: str = None, monthly_budget: int = None, icon: str = None) -> list[models.Category]:
        """Lists every Category; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if monthly_budget is not None:
            criteria.append(('monthly_budget', 'eq', monthly_budget))
        if icon is not None:
            criteria.append(('icon', 'eq', icon))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Category(**r) for r in found]

    def read_one(self, id: int = None) -> models.Category:
        """Reads one Category by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.CategoryNotFoundError)
        return models.Category(**record)

    def update(self, id: int = None, name: str = None, description: str = None, monthly_budget: int = None, icon: str = None) -> models.Category:
        """Updates an existing Category. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.CategoryNotFoundError(f"Category update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'description', 'monthly_budget', 'icon']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'description', 'monthly_budget', 'icon']:
            patch['name'] = name
        if description is not None and 'description' in ['id', 'name', 'description', 'monthly_budget', 'icon']:
            patch['description'] = description
        if monthly_budget is not None and 'monthly_budget' in ['id', 'name', 'description', 'monthly_budget', 'icon']:
            patch['monthly_budget'] = monthly_budget
        if icon is not None and 'icon' in ['id', 'name', 'description', 'monthly_budget', 'icon']:
            patch['icon'] = icon
        for unique_field in ['name']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise ValueError(f"Category with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.CategoryNotFoundError)
        return models.Category(**record)


class ExpenseRepository:
    ENTITY = "Expense"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, amount_cents: int = None, description: str = None, expense_date: Any = None, category_id: int = None, payment_method: str = None, is_recurring: bool = None) -> models.Expense:
        """Creates a new Expense. [crud:create: STANDARD_CRUD]"""
        values = {}
        if amount_cents is not None:
            values['amount_cents'] = amount_cents
        if description is not None:
            values['description'] = description
        if expense_date is not None:
            values['expense_date'] = expense_date
        if category_id is not None:
            values['category_id'] = category_id
        if payment_method is not None:
            values['payment_method'] = payment_method
        if is_recurring is not None:
            values['is_recurring'] = is_recurring
        unknown = [k for k in values if k not in ['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring']]
        if unknown:
            raise ValueError(f"cannot create Expense from {unknown}")
        if values.get('payment_method') is None:
            values['payment_method'] = 'cash'
        if values.get('payment_method') not in ['cash', 'card', 'transfer']:
            raise ValueError(f"Expense.payment_method must be one of ['cash', 'card', 'transfer']")
        if values.get('is_recurring') is None:
            values['is_recurring'] = False
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("category_id", "Category", "id", errors.CategoryNotFoundError)])
        return models.Expense(**record)

    def delete(self, id: int = None, amount_cents: int = None, description: str = None, expense_date: Any = None, category_id: int = None, payment_method: str = None, is_recurring: bool = None) -> None:
        """Deletes an existing Expense. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if amount_cents is not None:
            criteria.append(('amount_cents', 'eq', amount_cents))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if expense_date is not None:
            criteria.append(('expense_date', 'eq', expense_date))
        if category_id is not None:
            criteria.append(('category_id', 'eq', category_id))
        if payment_method is not None:
            criteria.append(('payment_method', 'eq', payment_method))
        if is_recurring is not None:
            criteria.append(('is_recurring', 'eq', is_recurring))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise errors.ExpenseNotFoundError(f"Expense delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def get_expenses_by_date_range(self, start_date: str = None, end_date: str = None, category_id: Optional[int] = None, payment_method: Optional[str] = None) -> List[models.Expense]:
        """Returns expenses within a given date range, optionally filtered by category or payment method. [crud:filter: FILTER_BY_FIELD: by parameter shape]"""
        criteria = []
        if start_date is not None:
            criteria.append(('expense_date', 'ge', start_date))
        if end_date is not None:
            criteria.append(('expense_date', 'le', end_date))
        if category_id is not None:
            criteria.append(('category_id', 'eq', category_id))
        if payment_method is not None:
            criteria.append(('payment_method', 'eq', payment_method))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Expense(**r) for r in found]

    def get_monthly_spending_summary(self, start_date: str = None, end_date: str = None) -> Dict[str, Dict[str, int]]:
        """Aggregates total spending per month across all expenses, grouped by category. [AGGREGATE_BY_FK_AND_DATE via answered slots: date_field=expense_date, target_field=amount_cents, aggregate_func=SUM]"""
        result = {}
        for record in self._store.select(self.ENTITY, []):
            if start_date is not None and str(record.get('expense_date') or '') < str(start_date):
                continue
            if end_date is not None and str(record.get('expense_date') or '') > str(end_date):
                continue
            key = record.get('category_id')
            result[key] = result.get(key, 0) + (record.get('amount_cents') or 0)
        return result

    def get_recurring_expenses(self, id: int = None) -> List[models.Expense]:
        """Identifies recurring expenses (same amount and category) that occur monthly and returns them with their recurrence pattern. [mechanical boolean filter]"""
        return _model_list(self._store.select(self.ENTITY, [('is_recurring', 'eq', True)]), models.Expense)

    def get_total_spent_by_category(self, start_date: str = None, end_date: str = None) -> Dict[int, int]:
        """Returns total amount spent per category within a date range. [AGGREGATE_BY_FK_AND_DATE via answered slots: date_field=expense_date, target_field=amount_cents, aggregate_func=SUM]"""
        result = {}
        for record in self._store.select(self.ENTITY, []):
            if start_date is not None and str(record.get('expense_date') or '') < str(start_date):
                continue
            if end_date is not None and str(record.get('expense_date') or '') > str(end_date):
                continue
            key = record.get('category_id')
            result[key] = result.get(key, 0) + (record.get('amount_cents') or 0)
        return result

    def get_yearly_spending_summary(self, year: int = None) -> Dict[str, Dict[str, int]]:
        """Returns total monthly spending per year, aggregated by month and category. [mechanical period sum]"""
        totals = {}
        for row in self._store.select(self.ENTITY, []):
            date = str(row.get('expense_date') or '')[:10]
            if not date.startswith(str(year)):
                continue
            key = date[:7]
            totals[key] = totals.get(key, 0) + (row.get('amount_cents') or 0)
        return dict(sorted(totals.items()))

    def read_all(self, amount_cents: int = None, description: str = None, expense_date: Any = None, category_id: int = None, payment_method: str = None, is_recurring: bool = None) -> list[models.Expense]:
        """Lists every Expense; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if amount_cents is not None:
            criteria.append(('amount_cents', 'eq', amount_cents))
        if description is not None:
            criteria.append(('description', 'eq', description))
        if expense_date is not None:
            criteria.append(('expense_date', 'eq', expense_date))
        if category_id is not None:
            criteria.append(('category_id', 'eq', category_id))
        if payment_method is not None:
            criteria.append(('payment_method', 'eq', payment_method))
        if is_recurring is not None:
            criteria.append(('is_recurring', 'eq', is_recurring))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Expense(**r) for r in found]

    def read_one(self, id: int = None) -> models.Expense:
        """Reads one Expense by its key. [crud:read_one: READ_ONE_BY_ID]"""
        record = self._store.get(self.ENTITY, self.PK, id, error=errors.ExpenseNotFoundError)
        return models.Expense(**record)

    def update(self, id: int = None, amount_cents: int = None, description: str = None, expense_date: Any = None, category_id: int = None, payment_method: str = None, is_recurring: bool = None) -> models.Expense:
        """Updates an existing Expense. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise errors.ExpenseNotFoundError(f"Expense update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring']:
            patch['id'] = id
        if amount_cents is not None and 'amount_cents' in ['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring']:
            patch['amount_cents'] = amount_cents
        if description is not None and 'description' in ['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring']:
            patch['description'] = description
        if expense_date is not None and 'expense_date' in ['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring']:
            patch['expense_date'] = expense_date
        if category_id is not None and 'category_id' in ['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring']:
            patch['category_id'] = category_id
        if payment_method is not None and 'payment_method' in ['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring']:
            patch['payment_method'] = payment_method
        if is_recurring is not None and 'is_recurring' in ['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring']:
            patch['is_recurring'] = is_recurring
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=errors.ExpenseNotFoundError)
        return models.Expense(**record)
