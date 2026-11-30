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


    def create_artwork(self, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: int = None, asking_price: int = None, status: str = None, room_id: int = None) -> None:
        """Creates a new Artwork. [mechanical CRUD wrapper]"""
        if catalog_ref is None or title is None or artist_name is None or acquisition_cost is None or asking_price is None or status is None:
            raise ValueError('missing required field')
        self._repos['ArtworkRepository'].create(catalog_ref=catalog_ref, title=title, artist_name=artist_name, acquisition_cost=acquisition_cost, asking_price=asking_price, status=status, room_id=room_id)

    def delete_artwork(self, id: int = None) -> None:
        """Deletes an existing Artwork. [mechanical CRUD wrapper]"""
        self._repos['ArtworkRepository'].delete(id=id)

    def read_all_artworks(self) -> list[models.Artwork]:
        """Lists every Artwork. [delegates to ArtworkRepository.read_all_artworks]"""
        return self._repos['ArtworkRepository'].read_all_artworks()

    def read_artwork_by_id(self, id: int = None) -> models.Artwork | None:
        """Reads one Artwork by its key. [mechanical standard read]"""
        return self._repos['ArtworkRepository'].read_one(id)

    def update_artwork(self, id: int = None, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: int = None, asking_price: int = None, status: str = None, room_id: int = None) -> None:
        """Updates an existing Artwork. [mechanical CRUD wrapper]"""
        self._repos['ArtworkRepository'].update(id=id, catalog_ref=catalog_ref, title=title, artist_name=artist_name, acquisition_cost=acquisition_cost, asking_price=asking_price, status=status, room_id=room_id)

    def validate_artwork_pricing(self, acquisition_cost: float = None, asking_price: float = None) -> bool:
        """Validates that an artwork's asking price exceeds its acquisition cost. If not, raises InvalidArtworkPricingError. [llm-written by server — review]"""
        if acquisition_cost is None or asking_price is None:
            return False
        if acquisition_cost >= asking_price:
            raise errors.InvalidArtworkPricingError
        return True


class ExhibitionRoomService:

    def __init__(self, repos):
        self._repos = repos


    def create_exhibition_room(self, name: str = None, floor: int = None, max_artworks: int = None) -> None:
        """Creates a new ExhibitionRoom. [delegates to ExhibitionRoomRepository.create_exhibition_room]"""
        return self._repos['ExhibitionRoomRepository'].create_exhibition_room(name, floor, max_artworks)

    def delete_exhibition_room(self, id: int = None) -> None:
        """Deletes an existing ExhibitionRoom. [delegates to ExhibitionRoomRepository.delete_exhibition_room]"""
        return self._repos['ExhibitionRoomRepository'].delete_exhibition_room(id)

    def read_all_exhibition_rooms(self) -> list[models.ExhibitionRoom]:
        """Lists every ExhibitionRoom. [delegates to ExhibitionRoomRepository.read_all_exhibition_rooms]"""
        return self._repos['ExhibitionRoomRepository'].read_all_exhibition_rooms()

    def read_exhibition_room_by_id(self, id: int = None) -> models.ExhibitionRoom | None:
        """Reads one ExhibitionRoom by its key. [mechanical standard read]"""
        return self._repos['ExhibitionRoomRepository'].read_one(id)

    def update_exhibition_room(self, id: int = None, name: str = None, floor: int = None, max_artworks: int = None) -> None:
        """Updates an existing ExhibitionRoom. [llm-written by generator-mechanical-fallback — review]"""
        return self._repos['ExhibitionRoomRepository'].update(id=id, name=name, floor=floor, max_artworks=max_artworks)
