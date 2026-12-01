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


def _filter_value(value):
    """Dates compare as ISO text, the form the store keeps."""
    return value.isoformat() if hasattr(value, "isoformat") else value



class ExpenseService:

    def __init__(self, repos):
        self._repos = repos


    def add_expense(self, amount_cents: int = None, description: str = None, category_id: int = None, expense_date: Optional[str] = None, payment_method: str = None, is_recurring: bool = None) -> models.Expense:
        """Adds a new expense. Validates that the category exists and that adding the expense does not exceed the category's monthly budget for the given month. [llm-written by server — review]"""
        expense_date = _as_date(expense_date)
        category = self._repos['CategoryRepository'].get_category_by_id(category_id)
        if category is None:
            raise errors.CategoryNotFoundError(f'Category with id {category_id} not found')
        created_expense = self._repos['ExpenseRepository'].create(amount_cents=amount_cents, description=description, expense_date=expense_date, category_id=category_id, payment_method=payment_method, is_recurring=is_recurring)
        budget_exceeded = self._repos['BudgetRepository'].check_budget_exceeded(category_id=category_id, month=str(created_expense.expense_date)[:7])
        if budget_exceeded:
            raise errors.BudgetExceededException(f'Budget exceeded for category {category_id} in month {str(created_expense.expense_date)[:7]}')
        return created_expense

    def delete_expense(self, id: int = None) -> None:
        """Deletes an expense by its ID. [mechanical CRUD wrapper]"""
        self._repos['ExpenseRepository'].delete(id=id)

    def detect_recurring(self) -> None:
        """Detects recurring expenses (same amount and category) that occur monthly and marks them as recurring in the database. [mechanical recurring detection]"""
        records = self._repos['ExpenseRepository'].read_all()
        groups = {}
        for record in records:
            key = (record.amount_cents, record.category_id)
            groups.setdefault(key, []).append(record)
        result = []
        for group in groups.values():
            months = {str(getattr(item, 'expense_date', None) or '')[:7] for item in group}
            if len(months) <= 1:
                continue
            for item in group:
                result.append(self._repos['ExpenseRepository'].update(item.id, is_recurring=True))
        return result

    def expenseexport(self, from_date: str = None, to_date: str = None, output: str = None) -> None:
        """Expenseexport. [llm-written by server — review]"""
        start_date = _as_date(from_date) if from_date is not None else None
        end_date = _as_date(to_date) if to_date is not None else None
        records = self._repos['ExpenseRepository'].read_all()
        filtered = []
        for record in records:
            date_str = str(record.expense_date or '')
            if start_date and date_str < str(start_date)[:10]:
                continue
            if end_date and date_str > str(end_date)[:10]:
                continue
            filtered.append(record)
        with open(output, 'w', newline='', encoding='utf-8') as handle:
            writer = csv.writer(handle)
            writer.writerow(['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring'])
            for record in filtered:
                writer.writerow([record.id, record.amount_cents, record.description or '', record.expense_date or '', record.category_id, record.payment_method or '', record.is_recurring])

    def expensereportyearly(self, year: str = None) -> None:
        """Expensereportyearly. [llm-written by server — review]"""
        records = self._repos['ExpenseRepository'].read_all()
        year_str = year if year is not None else None
        monthly_totals = {}
        category_spending = {}
        categories = self._repos['CategoryRepository'].read_all()
        category_ids = {cat.id for cat in categories}
        for record in records:
            expense_date = record.expense_date
            if year_str is not None and str(expense_date)[:4] != year_str:
                continue
            month = str(expense_date)[:7]
            month_key = f'{year_str}-{month}'
            monthly_totals[month_key] = monthly_totals.get(month_key, 0) + record.amount_cents
            category_id = record.category_id
            if category_id in category_ids:
                category_spending[category_id] = category_spending.get(category_id, 0) + record.amount_cents
        total_spent = sum(monthly_totals.values())
        monthly_spending = monthly_totals
        top_categories = []
        for category_id in category_ids:
            total = category_spending.get(category_id, 0)
            top_categories.append([category_id, total])
        top_categories.sort(key=lambda x: x[1], reverse=True)
        self._repos['ExpenseRepository'].read_all()
        return {'total_spent': total_spent, 'monthly_spending': monthly_spending, 'top_spending_categories': top_categories}

    def export_to_csv(self, file_path: str = None, start_date: Optional[str] = None, end_date: Optional[str] = None) -> None:
        """Exports filtered expenses to a CSV file at the specified path. [mechanical CSV export]"""
        records = self._repos['ExpenseRepository'].read_all()
        start = str(start_date)[:10] if start_date is not None else ''
        end = str(end_date)[:10] if end_date is not None else ''
        filtered = []
        for record in records:
            date = str(getattr(record, 'expense_date', None) or '')[:10]
            if start and date < start:
                continue
            if end and date > end:
                continue
            filtered.append(record)
        with open(file_path, 'w', newline='', encoding='utf-8') as handle:
            writer = csv.writer(handle)
            writer.writerow(['id', 'amount_cents', 'description', 'expense_date', 'category_id', 'payment_method', 'is_recurring'])
            for record in filtered:
                writer.writerow([record.id, record.amount_cents, '' if record.description is None else record.description, '' if record.expense_date is None else record.expense_date, record.category_id, '' if record.payment_method is None else record.payment_method, record.is_recurring])

    def get_category_spending(self, category_id: int = None, start_date: str = None, end_date: str = None) -> Dict[str, int]:
        """Returns aggregated spending for a category over a specified date range. [AGGREGATE_BY_FK_AND_DATE via extraction plan]"""
        records = self._repos['ExpenseRepository'].read_all()
        total = 0
        by_key = {}
        for record in records:
            if category_id is not None and record.category_id != category_id:
                continue
            when = str(record.expense_date or '')[:10]
            if start_date is not None and when < str(start_date)[:10]:
                continue
            when = str(record.expense_date or '')[:10]
            if end_date is not None and when > str(end_date)[:10]:
                continue
            value = record.amount_cents or 0
            total += value
            key = record.category_id
            by_key[key] = by_key.get(key, 0) + value
        return {'total_spending': total, 'category_spending': by_key}

    def get_expense_by_id(self, id: int = None) -> models.Expense:
        """Returns a single expense by its ID. [delegates to ExpenseRepository.read_one — renamed from get_expense_by_id]"""
        return self._repos['ExpenseRepository'].read_one(id)

    def get_monthly_report(self, month: str = None) -> Dict[str, Any]:
        """Returns a monthly report including total spending, per-category breakdown, and budget status (on_track/warning/exceeded) for a given month in 'YYYY-MM' format. [llm-written by server — review]"""
        records = self._repos['ExpenseRepository'].read_all()
        month_start = f'{month}-01'
        month_end = f'{month}-31'
        year, month_num = month.split('-')
        month_end_date = calendar.monthrange(int(year), int(month_num))[1]
        month_end = f'{year}-{month_num}-{month_end_date}'
        filtered_records = []
        for record in records:
            expense_date_str = str(record.expense_date or '')
            if not expense_date_str:
                continue
            date_part = expense_date_str[:10]
            if date_part.startswith(month_start) and date_part <= month_end:
                filtered_records.append(record)
        total_spent = sum((record.amount_cents for record in filtered_records))
        category_spending = {}
        for record in filtered_records:
            category_id = record.category_id
            amount = record.amount_cents
            category_spending[category_id] = category_spending.get(category_id, 0) + amount
        budget_status = {}
        for category_id in category_spending.keys():
            budget = self._repos['BudgetRepository'].get_budget_by_category_and_month(category_id=category_id, month=month)
            if not budget:
                budget_status[category_id] = 'on_track'
                continue
            limit = budget.amount_limit_cents
            if category_spending.get(category_id, 0) > limit:
                budget_status[category_id] = 'exceeded'
            elif category_spending.get(category_id, 0) >= limit * 0.9:
                budget_status[category_id] = 'warning'
            else:
                budget_status[category_id] = 'on_track'
        return {'total_spent': total_spent, 'category_spending': category_spending, 'budget_status': budget_status}

    def get_yearly_summary(self, year: int = None) -> Dict[str, Any]:
        """Returns a yearly summary including monthly totals, top spending categories, and average monthly spend. [llm-written by server — review]"""
        records = self._repos['ExpenseRepository'].read_all()
        year_str = str(year) if year is not None else None
        monthly_totals = {}
        category_spending = {}
        categories = self._repos['CategoryRepository'].read_all()
        category_ids = {cat.id for cat in categories}
        for record in records:
            expense_date = record.expense_date
            if year_str is not None and str(expense_date)[:4] != year_str:
                continue
            month = str(expense_date)[:7]
            month_key = f'{year_str}-{month}'
            monthly_totals[month_key] = monthly_totals.get(month_key, 0) + record.amount_cents
            category_id = record.category_id
            if category_id in category_ids:
                category_spending[category_id] = category_spending.get(category_id, 0) + record.amount_cents
        total_spent = sum(monthly_totals.values())
        monthly_spending = monthly_totals
        top_categories = []
        for category_id in category_ids:
            total = category_spending.get(category_id, 0)
            top_categories.append([category_id, total])
        top_categories.sort(key=lambda x: x[1], reverse=True)
        return {'total_spent': total_spent, 'monthly_spending': monthly_spending, 'top_spending_categories': top_categories}

    def list_expenses(self, category_id: Optional[int] = None, start_date: Optional[datetime.date] = None, end_date: Optional[datetime.date] = None, payment_method: Optional[str] = None) -> List[models.Expense]:
        """Lists expenses filtered by optional category, date range, and payment method. All parameters are optional; omitting them returns all expenses. [composes ExpenseRepository.read_all over FILTER_WITH_PAGINATION: by parameter shape]"""
        records = self._repos['ExpenseRepository'].read_all()
        criteria = []
        if category_id is not None:
            criteria.append(('category_id', 'eq', category_id))
        if start_date is not None:
            criteria.append(('expense_date', 'ge', start_date))
        if end_date is not None:
            criteria.append(('expense_date', 'le', end_date))
        if payment_method is not None:
            criteria.append(('payment_method', 'eq', payment_method))
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(_filter_value(row.get(field)), operator,
                          _filter_value(value))
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def update_expense(self, id: int = None, amount_cents: int = None, description: str = None, expense_date: datetime.date = None, category_id: int = None, payment_method: str = None, is_recurring: bool = None) -> models.Expense:
        """Updates an existing expense's fields. Validates that the category exists and that the updated expense does not exceed the category's monthly budget. [llm-written by server — review]"""
        record = self._repos['ExpenseRepository'].read_one(id)
        if record is None:
            raise errors.ExpenseNotFoundError(f'Expense with id {id} not found')
        if category_id is not None:
            category = self._repos['CategoryRepository'].get_category_by_id(category_id)
            if category is None:
                raise errors.CategoryNotFoundError(f'Category with id {category_id} not found')
        updated_record = self._repos['ExpenseRepository'].update(id=id, amount_cents=amount_cents, description=description, expense_date=expense_date, category_id=category_id, payment_method=payment_method, is_recurring=is_recurring)
        if category_id is not None:
            budget_exceeded = self._repos['BudgetRepository'].check_budget_exceeded(category_id=category_id, month=str(updated_record.expense_date)[:7])
            if budget_exceeded:
                raise errors.BudgetExceededException(f'Budget exceeded for category {category_id} in month {str(updated_record.expense_date)[:7]}')
        return updated_record
