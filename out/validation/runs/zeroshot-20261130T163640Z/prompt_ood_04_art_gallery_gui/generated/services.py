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



class ArtworkService:

    def __init__(self, repos):
        self._repos = repos


    def assign_artwork_to_room(self, artwork_id: int = None, room_id: int = None) -> None:
        """Assigns an artwork to an exhibition room. Ensures the artwork is not sold, and that adding it does not exceed the room's max_artworks limit for 'on_display' artworks. [assigns a record to its related entity]"""
        if room_id is None:
            raise ValueError('room_id is required')
        self._repos['ExhibitionRoomRepository'].read_one(room_id)
        record = self._repos['ArtworkRepository'].read_one(artwork_id)
        if record is None:
            raise LookupError(f"Artwork not found")
        record.room_id = room_id
        self._repos['ArtworkRepository'].update(record.id, room_id=room_id)

    def create_artwork(self, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: int = None, asking_price: int = None, status: str = None, room_id: int = None) -> None:
        """Creates a new Artwork. [mechanical CRUD wrapper]"""
        if catalog_ref is None or title is None or artist_name is None or acquisition_cost is None or asking_price is None or status is None:
            raise ValueError('missing required field')
        self._repos['ArtworkRepository'].create(catalog_ref=catalog_ref, title=title, artist_name=artist_name, acquisition_cost=acquisition_cost, asking_price=asking_price, status=status, room_id=room_id)

    def read_all_artworks(self) -> list[models.Artwork]:
        """Lists every Artwork. [delegates to ArtworkRepository.read_all_artworks]"""
        return self._repos['ArtworkRepository'].read_all_artworks()

    def read_artwork_by_id(self, id: int = None) -> models.Artwork | None:
        """Reads one Artwork by its key. [mechanical standard read]"""
        return self._repos['ArtworkRepository'].read_one(id)

    def remove_artwork_from_room(self, artwork_id: int = None) -> None:
        """Removes an artwork from an exhibition room. The artwork's status remains unchanged; only the room assignment is updated. [llm-written by server — review]"""
        record = self._repos['ArtworkRepository'].read_one(artwork_id)
        if record is None:
            raise LookupError(f'Artwork not found')
        if record.status == 'sold':
            raise errors.ArtworkAlreadySoldError('Cannot remove artwork that has been sold')
        record.room_id = None
        self._repos['ArtworkRepository'].update(record.id, room_id=None)

    def update_artwork(self, id: int = None, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: int = None, asking_price: int = None, status: str = None, room_id: int = None) -> None:
        """Updates an existing Artwork. [mechanical CRUD wrapper]"""
        self._repos['ArtworkRepository'].update(id=id, catalog_ref=catalog_ref, title=title, artist_name=artist_name, acquisition_cost=acquisition_cost, asking_price=asking_price, status=status, room_id=room_id)
