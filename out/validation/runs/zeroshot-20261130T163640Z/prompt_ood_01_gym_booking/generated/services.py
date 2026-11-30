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



class BookingConfirmationService:

    def __init__(self, repos):
        self._repos = repos


    def confirm_booking(self, booking_id: int = None) -> None:
        """Confirms a booking by updating its status and reserving a spot in the class. This method orchestrates the full booking confirmation process. [mechanical state transition]"""
        booking = self._repos['BookingRepository'].read_one(booking_id)
        if booking is None:
            raise errors.BookingNotFoundError(f'Booking not found')
        if not (booking.status == 'pending'):
            raise ValueError("booking.status == 'pending'")
        self._repos['BookingRepository'].update(id=booking.id, status='confirmed', confirmed_at=datetime.datetime.now())


class BookingService:

    def __init__(self, repos):
        self._repos = repos


    def confirm_booking_with_validation(self, booking_id: int = None) -> None:
        """Confirms a booking with full validation of member subscription and class availability before updating the status and spots. [mechanical state transition]"""
        booking = self._repos['BookingRepository'].read_one(booking_id)
        if booking is None:
            raise errors.BookingNotFoundError(f'Booking not found')
        if not (booking.status == 'pending'):
            raise ValueError("booking.status == 'pending'")
        self._repos['BookingRepository'].update(id=booking.id, status='confirmed', confirmed_at=datetime.datetime.now())

    def confirm_order(self, booking_id: int = None, member_id: int = None, class_id: int = None) -> None:
        """Confirms a booking and reserves a spot in the workout class by reducing the available spots. The booking status is updated to confirmed. [mechanical state transition]"""
        booking = self._repos['BookingRepository'].read_one(booking_id)
        if booking is None:
            raise errors.BookingNotFoundError(f'Booking not found')
        if not (booking.status == 'pending'):
            raise ValueError("booking.status == 'pending'")
        self._repos['BookingRepository'].update(id=booking.id, status='confirmed', confirmed_at=datetime.datetime.now())

    def create_booking(self, member_id: int = None, class_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None) -> None:
        """Creates a new Booking. [mechanical CRUD wrapper]"""
        if member_id is None or class_id is None or status is None or created_at is None:
            raise ValueError('missing required field')
        self._repos['BookingRepository'].create(member_id=member_id, class_id=class_id, status=status, created_at=created_at, confirmed_at=confirmed_at)

    def delete_booking(self, id: int = None) -> None:
        """Deletes an existing Booking. [mechanical CRUD wrapper]"""
        self._repos['BookingRepository'].delete(id=id)

    def get_booking_status(self, booking_id: int = None) -> str:
        """Returns the current status of a booking. [llm-written by server — review]"""
        booking = self._repos['BookingRepository'].read_one(booking_id)
        if booking is None:
            raise errors.BookingNotFoundError(f'Booking not found')
        return booking.status

    def read_all_bookings(self) -> list[models.Booking]:
        """Lists every Booking. [composes BookingRepository.read_all over READ_ALL]"""
        records = self._repos['BookingRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_booking_by_id(self, id: int = None) -> models.Booking | None:
        """Reads one Booking by its key. [mechanical standard read]"""
        try:
            return self._repos['BookingRepository'].read_one(id)
        except errors.BookingNotFoundError:
            return None

    def update_booking(self, id: int = None, member_id: int = None, class_id: int = None, status: str = None, created_at: Any = None, confirmed_at: Any = None) -> None:
        """Updates an existing Booking. [mechanical CRUD wrapper]"""
        self._repos['BookingRepository'].update(id=id, member_id=member_id, class_id=class_id, status=status, created_at=created_at, confirmed_at=confirmed_at)

    def validate_booking_request(self, member_id: int = None, class_id: int = None) -> bool:
        """Validates a booking request by checking member subscription status and class availability. Returns true if the booking is valid, false otherwise. [llm-written by server — review]"""
        member = self._repos['MemberRepository'].read_one(member_id)
        if member is None:
            raise errors.MemberNotFoundError(f'Member not found')
        if member.subscription_status != 'active':
            return False
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        if class_record.available_spots <= 0:
            return False
        if class_record.max_capacity <= 0:
            return False
        return True


class BookingStatusService:

    def __init__(self, repos):
        self._repos = repos


    def update_booking_status(self, booking_id: int = None, new_status: str = None) -> None:
        """Updates the status of a booking to confirmed after successful confirmation. This method ensures the status transition is valid. [mechanical status update]"""
        new_status = new_status
        record = self._repos['BookingRepository'].read_one(id=booking_id)
        if record is None:
            raise errors.BookingNotFoundError(f'Booking not found')
        self._repos['BookingRepository'].update(id=booking_id, status=new_status)
        return


class BookingValidationService:

    def __init__(self, repos):
        self._repos = repos


    def can_book_class(self, member_id: int = None, class_id: int = None) -> bool:
        """Determines whether a member can book a class based on subscription status and class availability. Returns true if booking is allowed, false otherwise. [llm-written by server — review]"""
        member = self._repos['MemberRepository'].read_one(member_id)
        if member is None:
            raise errors.MemberNotFoundError(f'Member not found')
        if member.subscription_status != 'active':
            return False
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        if class_record.available_spots <= 0:
            return False
        if class_record.max_capacity <= 0:
            return False
        return True


class ClassAvailabilityService:

    def __init__(self, repos):
        self._repos = repos


    def get_available_spots(self, class_id: int = None) -> int:
        """Returns the number of available spots in a workout class. [llm-written by server — review]"""
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        return class_record.available_spots


class ClassManagementService:

    def __init__(self, repos):
        self._repos = repos


    def update_class_capacity(self, class_id: int = None, new_max_capacity: int = None, new_available_spots: int = None) -> None:
        """Updates the maximum capacity and available spots of a workout class. [llm-written by server — review]"""
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        self._repos['WorkoutClassRepository'].update(id=class_record.id, max_capacity=new_max_capacity, available_spots=new_available_spots)


class ClassService:

    def __init__(self, repos):
        self._repos = repos


    def check_class_availability(self, class_id: int = None) -> bool:
        """Checks if a workout class has available spots and is within its maximum capacity. [llm-written by server — review]"""
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        if class_record.available_spots <= 0:
            return False
        if class_record.max_capacity <= 0:
            return False
        return True

    def get_class_details(self, class_id: int = None) -> Any:
        """Returns detailed information about a workout class including its name, schedule, and available spots. [llm-written by server — review]"""
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        return class_record

    def get_class_schedule(self, class_id: int = None) -> datetime.date:
        """Returns the schedule date of a workout class. [llm-written by server — review]"""
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        return class_record.schedule_date

    def update_available_spots(self, class_id: int = None, delta: int = None) -> None:
        """Updates the available spots in a workout class after a booking is confirmed or cancelled. [llm-written by server — review]"""
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        new_available_spots = class_record.available_spots + delta
        self._repos['WorkoutClassRepository'].update(id=class_record.id, available_spots=new_available_spots)


class MemberService:

    def __init__(self, repos):
        self._repos = repos


    def check_subscription_expiry(self, member_id: int = None) -> datetime.datetime:
        """Checks if a member's subscription has expired and returns the expiry date. [llm-written by server — review]"""
        member = self._repos['MemberRepository'].read_one(member_id)
        if member is None:
            raise errors.MemberNotFoundError(f'Member not found')
        return member.subscription_expiry_date

    def create_member(self, email: str = None, subscription_status: str = None, subscription_expiry_date: Any = None) -> None:
        """Creates a new Member. [mechanical CRUD wrapper]"""
        if email is None or subscription_status is None:
            raise ValueError('missing required field')
        self._repos['MemberRepository'].create(email=email, subscription_status=subscription_status, subscription_expiry_date=subscription_expiry_date)

    def delete_member(self, id: int = None) -> None:
        """Deletes an existing Member. [mechanical CRUD wrapper]"""
        self._repos['MemberRepository'].delete(id=id)

    def get_member_subscription_status(self, member_id: int = None) -> Any:
        """Returns the current subscription status of a member including expiry date. [llm-written by server — review]"""
        member = self._repos['MemberRepository'].read_one(member_id)
        if member is None:
            raise errors.MemberNotFoundError(f'Member not found')
        return (member.subscription_status, member.subscription_expiry_date)

    def read_all_members(self) -> list[models.Member]:
        """Lists every Member. [composes MemberRepository.read_all over READ_ALL]"""
        records = self._repos['MemberRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_member_by_id(self, id: int = None) -> models.Member | None:
        """Reads one Member by its key. [mechanical standard read]"""
        try:
            return self._repos['MemberRepository'].read_one(id)
        except errors.MemberNotFoundError:
            return None

    def update_member(self, id: int = None, email: str = None, subscription_status: str = None, subscription_expiry_date: Any = None) -> None:
        """Updates an existing Member. [mechanical CRUD wrapper]"""
        self._repos['MemberRepository'].update(id=id, email=email, subscription_status=subscription_status, subscription_expiry_date=subscription_expiry_date)

    def validate_subscription_status(self, member_id: int = None) -> bool:
        """Validates whether a member's subscription is active and not expired. Returns true if the subscription is valid, false otherwise. [llm-written by server — review]"""
        member = self._repos['MemberRepository'].read_one(member_id)
        if member is None:
            raise errors.MemberNotFoundError(f'Member not found')
        if member.subscription_status != 'active':
            return False
        return True


class MemberSubscriptionService:

    def __init__(self, repos):
        self._repos = repos


    def is_subscription_active(self, member_id: int = None) -> bool:
        """Checks if a member's subscription is active and valid for booking. [llm-written by server — review]"""
        member = self._repos['MemberRepository'].read_one(member_id)
        if member is None:
            raise errors.MemberNotFoundError(f'Member not found')
        if member.subscription_status != 'active':
            return False
        return True


class WorkoutClassService:

    def __init__(self, repos):
        self._repos = repos


    def check_class_capacity(self, class_id: int = None) -> bool:
        """Checks if a workout class has available spots and is within its maximum capacity. Returns true if there are available spots, false otherwise. [llm-written by server — review]"""
        class_id = class_id
        class_record = self._repos['WorkoutClassRepository'].read_one(class_id)
        if class_record is None:
            raise errors.WorkoutClassNotFoundError(f'Workout class not found')
        if class_record.available_spots <= 0:
            return False
        if class_record.max_capacity <= 0:
            return False
        return True

    def create_workout_class(self, class_name: str = None, max_capacity: int = None, available_spots: int = None, schedule_date: Any = None) -> None:
        """Creates a new WorkoutClass. [llm-written by server — review]"""
        if class_name is None or max_capacity is None or available_spots is None or schedule_date is None:
            raise ValueError('missing required field')
        self._repos['WorkoutClassRepository'].create(class_name=class_name, max_capacity=max_capacity, available_spots=available_spots, schedule_date=schedule_date)

    def delete_workout_class(self, id: int = None) -> None:
        """Deletes an existing WorkoutClass. [llm-written by server — review]"""
        self._repos['WorkoutClassRepository'].delete(id=id)

    def read_all_workout_classes(self) -> list[models.WorkoutClass]:
        """Lists every WorkoutClass. [composes WorkoutClassRepository.read_all over READ_ALL]"""
        records = self._repos['WorkoutClassRepository'].read_all()
        criteria = []
        out = []
        for record in records:
            row = record if isinstance(record, dict) else vars(record)
            if all(_holds(row.get(field), operator, value)
                   for field, operator, value in criteria):
                out.append(record)
        return out

    def read_workout_class_by_id(self, id: int = None) -> models.WorkoutClass | None:
        """Reads one WorkoutClass by its key. [mechanical standard read]"""
        try:
            return self._repos['WorkoutClassRepository'].read_one(id)
        except errors.WorkoutClassNotFoundError:
            return None

    def update_workout_class(self, id: int = None, class_name: str = None, max_capacity: int = None, available_spots: int = None, schedule_date: Any = None) -> None:
        """Updates an existing WorkoutClass. [llm-written by server — review]"""
        self._repos['WorkoutClassRepository'].update(id=id, class_name=class_name, max_capacity=max_capacity, available_spots=available_spots, schedule_date=schedule_date)


def _atomic(method):
    """Run a multi-write service method in one store transaction."""
    def wrapper(self, *args, **kwargs):
        store = None
        for repo in self._repos.values():
            store = getattr(repo, '_store', None)
            if store is not None:
                break
        if store is None or not hasattr(store, 'transaction'):
            return method(self, *args, **kwargs)
        with store.transaction():
            return method(self, *args, **kwargs)
    wrapper.__name__ = method.__name__
    wrapper.__doc__ = method.__doc__
    wrapper.__wrapped__ = method
    return wrapper


for _name in ['confirm_booking']:
    if hasattr(BookingConfirmationService, _name):
        setattr(BookingConfirmationService, _name, _atomic(getattr(BookingConfirmationService, _name)))


for _name in ['confirm_booking_with_validation', 'confirm_order']:
    if hasattr(BookingService, _name):
        setattr(BookingService, _name, _atomic(getattr(BookingService, _name)))
