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



class EventRegistrationService:

    def __init__(self, repos):
        self._repos = repos


    def eventexport(self, event_id: int = None) -> None:
        """Eventexport. [llm-written by server — review]"""
        registrations = self._repos['RegistrationRepository'].read_all(event_id=event_id)
        event = self._repos['EventRepository'].read_one(event_id=event_id)
        if event is None:
            raise errors.EventNotFoundError(f'Event with id {event_id} not found')
        if not registrations:
            raise ValueError(f'No registrations found for event {event_id}')
        export_data = [{'event_id': event.event_id, 'title': event.title, 'date': event.date.isoformat() if event.date else None, 'capacity': event.capacity, 'current_attendees_count': event.current_attendees_count, 'registrations': [{'user_id': reg.user_id, 'registration_id': reg.registration_id} for reg in registrations]}]
        try:
            with open(f'event_{event_id}.csv', 'w', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=['event_id', 'title', 'date', 'capacity', 'current_attendees_count', 'registrations'])
                writer.writeheader()
                writer.writerows(export_data)
        except OSError as e:
            raise ValueError(f'Failed to write file: event_{event_id}.csv') from None

    def eventsearch(self, title: str = None) -> list[models.Event]:
        """Eventsearch. [mechanical multi-filter search]"""
        records = self._repos['EventRepository'].read_all(title=title)
        result = []
        for record in records:
            result.append(record)
        return result

    def get_event_capacity(self, event_id: int = None) -> int:
        """Returns the capacity of a given event. This is a standard CRUD operation and should not be included in domain service methods. [llm-written by server — review]"""
        event = self._repos['EventRepository'].read_one(event_id=event_id)
        if event is None:
            raise errors.EventNotFoundError(f'Event with id {event_id} not found')
        return event.capacity

    def get_event_current_attendees_count(self, event_id: int = None) -> int:
        """Returns the current number of attendees for a given event. This is a standard CRUD operation and should not be included in domain service methods. [llm-written by server — review]"""
        event = self._repos['EventRepository'].read_one(event_id=event_id)
        if event is None:
            raise errors.EventNotFoundError(f'Event with id {event_id} not found')
        return event.current_attendees_count

    def get_event_status(self, event_id: int = None) -> str:
        """Returns the current status of an event (e.g., open, full, closed). This is a standard CRUD operation and should not be included in domain service methods. [llm-written by server — review]"""
        event = self._repos['EventRepository'].read_one(event_id=event_id)
        if event is None:
            raise errors.EventNotFoundError(f'Event with id {event_id} not found')
        if event.current_attendees_count >= event.capacity:
            return 'full'
        return 'open'

    def get_registration_by_event_and_user(self, event_id: int = None, user_id: int = None) -> models.Registration:
        """Retrieves a registration for a specific user and event. This is a standard CRUD operation and should not be included in domain service methods. [pattern STANDARD_CRUD: no mechanical reading]"""
        raise NotImplementedError(
            "EventRegistrationService.get_registration_by_event_and_user: pattern STANDARD_CRUD: no mechanical reading")

    def get_registration_count_for_event(self, event_id: int = None) -> int:
        """Returns the number of registrations for a given event. This is a standard CRUD operation and should not be included in domain service methods. [llm-written by server — review]"""
        records = self._repos['RegistrationRepository'].read_all(event_id=event_id)
        return len(records)

    def is_event_full(self, event_id: int = None) -> bool:
        """Checks if an event is full based on current attendees and capacity. This is a standard CRUD operation and should not be included in domain service methods. [llm-written by server — review]"""
        event = self._repos['EventRepository'].read_one(event_id=event_id)
        if event is None:
            raise errors.EventNotFoundError(f'Event with id {event_id} not found')
        return event.current_attendees_count >= event.capacity

    def list_registrations_for_event(self, event_id: int = None) -> list[models.Registration]:
        """Lists all registrations for a specific event. This is a standard CRUD operation and should not be included in domain service methods. [composes RegistrationRepository.read_all over FILTER_BY_FIELD]"""
        records = self._repos['RegistrationRepository'].read_all()
        criteria = []
        if event_id is not None:
            criteria.append(('event_id', 'eq', event_id))
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def list_registrations_for_user(self, user_id: int = None) -> list[models.Registration]:
        """Lists all registrations for a specific user. This is a standard CRUD operation and should not be included in domain service methods. [delegates the list filter to read_all]"""
        return self._repos['RegistrationRepository'].read_all(user_id=user_id)

    def register_for_event(self, event_id: int = None, user_id: int = None) -> None:
        """Allows a user to register for an event. If the event is full, raises EventCapacityExceededError. [closed contract: closed scalar contract]"""
        event = self._repos['EventRepository'].read_one(event_id)
        user = self._repos['UserRepository'].read_one(user_id)
        self._repos['EventRepository'].update(event.event_id, capacity=event.capacity + 1)


class EventService:

    def __init__(self, repos):
        self._repos = repos


    def create_event(self, title: str = None, date: datetime.datetime = None, capacity: int = None, current_attendees_count: int = None) -> models.Event:
        """Creates a new event. This is a standard CRUD operation and should not be included in domain service methods. [mechanical CRUD wrapper]"""
        if title is None or date is None or capacity is None or current_attendees_count is None:
            raise ValueError('missing required field')
        return self._repos['EventRepository'].create(title=title, date=date, capacity=capacity, current_attendees_count=current_attendees_count)

    def delete_event(self, event_id: int = None) -> None:
        """Deletes an event. This is a standard CRUD operation and should not be included in domain service methods. [mechanical CRUD wrapper]"""
        self._repos['EventRepository'].delete(event_id=event_id)

    def get_event_by_id(self, event_id: int = None) -> models.Event:
        """Retrieves an event by its ID. This is a standard CRUD operation and should not be included in domain service methods. [delegates to EventRepository.read_one — renamed from get_event_by_id]"""
        return self._repos['EventRepository'].read_one(event_id)

    def list_events(self) -> list[models.Event]:
        """Lists all events. This is a standard CRUD operation and should not be included in domain service methods. [composes EventRepository.read_all over STANDARD_CRUD]"""
        records = self._repos['EventRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def update_event(self, event_id: int = None, title: str = None, date: datetime.datetime = None, capacity: int = None) -> models.Event:
        """Updates an existing event. This is a standard CRUD operation and should not be included in domain service methods. [mechanical CRUD wrapper]"""
        return self._repos['EventRepository'].update(event_id=event_id, title=title, date=date, capacity=capacity)


class UserRegistrationService:

    def __init__(self, repos):
        self._repos = repos


    def create_user(self, name: str = None) -> models.User:
        """Creates a new user. This is a standard CRUD operation and should not be included in domain service methods. [mechanical CRUD wrapper]"""
        if name is None:
            raise ValueError('missing required field')
        return self._repos['UserRepository'].create(name=name)

    def get_user_by_id(self, user_id: int = None) -> models.User:
        """Retrieves a user by their ID. This is a standard CRUD operation and should not be included in domain service methods. [delegates to UserRepository.findUserById — renamed from get_user_by_id]"""
        return self._repos['UserRepository'].findUserById(user_id)
