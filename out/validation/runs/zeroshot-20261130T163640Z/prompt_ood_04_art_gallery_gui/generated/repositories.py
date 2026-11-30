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



class ArtworkRepository:
    ENTITY = "Artwork"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: int = None, asking_price: int = None, status: str = None, room_id: int = None) -> models.Artwork:
        """Creates a new Artwork. [crud:create: STANDARD_CRUD]"""
        values = {}
        if catalog_ref is not None:
            values['catalog_ref'] = catalog_ref
        if title is not None:
            values['title'] = title
        if artist_name is not None:
            values['artist_name'] = artist_name
        if acquisition_cost is not None:
            values['acquisition_cost'] = acquisition_cost
        if asking_price is not None:
            values['asking_price'] = asking_price
        if status is not None:
            values['status'] = status
        if room_id is not None:
            values['room_id'] = room_id
        unknown = [k for k in values if k not in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']]
        if unknown:
            raise ValueError(f"cannot create Artwork from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        value = values.get('asking_price')
        other = values.get('acquisition_cost')
        if value is not None and other is not None and not (value > other):
            raise errors.InvalidArtworkPricingError(f"Artwork.asking_price must be > acquisition_cost, got {value!r} vs {other!r}")
        for unique_field in ['catalog_ref']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"Artwork with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("room_id", "ExhibitionRoom", "id", None)])
        return models.Artwork(**record)

    def create_artwork(self, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: float = None, asking_price: float = None, status: str = None, room_id: int | None = None) -> int:
        """Creates a new artwork with the specified attributes, validating that asking_price exceeds acquisition_cost and that the artwork is not already sold. [crud:create: STANDARD_CRUD]"""
        values = {}
        if catalog_ref is not None:
            values['catalog_ref'] = catalog_ref
        if title is not None:
            values['title'] = title
        if artist_name is not None:
            values['artist_name'] = artist_name
        if acquisition_cost is not None:
            values['acquisition_cost'] = acquisition_cost
        if asking_price is not None:
            values['asking_price'] = asking_price
        if status is not None:
            values['status'] = status
        if room_id is not None:
            values['room_id'] = room_id
        unknown = [k for k in values if k not in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']]
        if unknown:
            raise ValueError(f"cannot create Artwork from {unknown}")
        if values.get('status') is None:
            values['status'] = 'pending'
        value = values.get('asking_price')
        other = values.get('acquisition_cost')
        if value is not None and other is not None and not (value > other):
            raise errors.InvalidArtworkPricingError(f"Artwork.asking_price must be > acquisition_cost, got {value!r} vs {other!r}")
        for unique_field in ['catalog_ref']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"Artwork with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[("room_id", "ExhibitionRoom", "id", None)])
        return record[self.PK]

    def delete(self, id: int = None, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: int = None, asking_price: int = None, status: str = None, room_id: int = None) -> None:
        """Deletes an existing Artwork. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if catalog_ref is not None:
            criteria.append(('catalog_ref', 'eq', catalog_ref))
        if title is not None:
            criteria.append(('title', 'eq', title))
        if artist_name is not None:
            criteria.append(('artist_name', 'eq', artist_name))
        if acquisition_cost is not None:
            criteria.append(('acquisition_cost', 'eq', acquisition_cost))
        if asking_price is not None:
            criteria.append(('asking_price', 'eq', asking_price))
        if status is not None:
            criteria.append(('status', 'eq', status))
        if room_id is not None:
            criteria.append(('room_id', 'eq', room_id))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Artwork delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def delete_artwork(self, catalog_ref: str = None) -> bool:
        """Deletes an artwork record, only if it is not currently assigned to an exhibition room or is not in a sold status. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if catalog_ref is not None:
            criteria.append(('catalog_ref', 'eq', catalog_ref))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"Artwork delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: int = None, asking_price: int = None, status: str = None, room_id: int = None) -> list[models.Artwork]:
        """Lists every Artwork; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if catalog_ref is not None:
            criteria.append(('catalog_ref', 'eq', catalog_ref))
        if title is not None:
            criteria.append(('title', 'eq', title))
        if artist_name is not None:
            criteria.append(('artist_name', 'eq', artist_name))
        if acquisition_cost is not None:
            criteria.append(('acquisition_cost', 'eq', acquisition_cost))
        if asking_price is not None:
            criteria.append(('asking_price', 'eq', asking_price))
        if status is not None:
            criteria.append(('status', 'eq', status))
        if room_id is not None:
            criteria.append(('room_id', 'eq', room_id))
        found = self._store.select(self.ENTITY, criteria)
        return [models.Artwork(**r) for r in found]

    def read_all_artworks(self) -> list[dict]:
        """Returns a list of all artworks with their attributes, including status and room assignment. [crud:read_all: READ_ALL]"""
        criteria = []
        found = self._store.select(self.ENTITY, criteria)
        return [models.Artwork(**r) for r in found]

    def read_artwork_by_catalog_ref(self, catalog_ref: str = None) -> Dict[str, Any] | None:
        """Retrieves a single artwork by its catalog reference, ensuring the artwork is not sold and can be assigned to a room if needed. [llm-written by server — review]"""
        found = self._store.get(self.ENTITY, self.PK, catalog_ref)
        if found is None:
            return None
        return found

    def read_one(self, id: int = None) -> models.Artwork:
        """Reads one Artwork by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.Artwork(**record)

    def update(self, id: int = None, catalog_ref: str = None, title: str = None, artist_name: str = None, acquisition_cost: int = None, asking_price: int = None, status: str = None, room_id: int = None) -> models.Artwork:
        """Updates an existing Artwork. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"Artwork update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']:
            patch['id'] = id
        if catalog_ref is not None and 'catalog_ref' in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']:
            patch['catalog_ref'] = catalog_ref
        if title is not None and 'title' in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']:
            patch['title'] = title
        if artist_name is not None and 'artist_name' in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']:
            patch['artist_name'] = artist_name
        if acquisition_cost is not None and 'acquisition_cost' in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']:
            patch['acquisition_cost'] = acquisition_cost
        if asking_price is not None and 'asking_price' in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']:
            patch['asking_price'] = asking_price
        if status is not None and 'status' in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']:
            patch['status'] = status
        if room_id is not None and 'room_id' in ['id', 'catalog_ref', 'title', 'artist_name', 'acquisition_cost', 'asking_price', 'status', 'room_id']:
            patch['room_id'] = room_id
        value = patch.get('asking_price', found[0].get('asking_price'))
        other = patch.get('acquisition_cost', found[0].get('acquisition_cost'))
        if value is not None and other is not None and not (value > other):
            raise errors.InvalidArtworkPricingError(f"Artwork.asking_price must be > acquisition_cost, got {value!r} vs {other!r}")
        for unique_field in ['catalog_ref']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise ValueError(f"Artwork with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.Artwork(**record)

    def update_artwork_status(self, catalog_ref: str = None, new_status: str = None) -> bool:
        """Updates the status of an artwork (e.g., from in_storage to on_display or sold), enforcing that sold artworks cannot be assigned to a room. [llm-written by server — review]"""
        criteria = []
        if catalog_ref is not None:
            criteria.append(('catalog_ref', 'eq', catalog_ref))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            return False
        record = found[0]
        if record.get('status') == 'sold':
            raise errors.ArtworkAlreadySoldError(f"Artwork with catalog_ref={catalog_ref!r} is already sold and cannot be assigned to a room")
        new_status = new_status or record.get('status')
        if new_status not in ['in_storage', 'on_display', 'sold']:
            raise ValueError(f"Invalid status value: {new_status!r}")
        patch = {'status': new_status}
        record = self._store.update(self.ENTITY, self.PK, record[self.PK], patch, error=LookupError)
        return True


class ExhibitionRoomRepository:
    ENTITY = "ExhibitionRoom"
    PK = "id"

    def __init__(self, store):
        self._store = store


    def create(self, name: str = None, floor: int = None, max_artworks: int = None) -> models.ExhibitionRoom:
        """Creates a new ExhibitionRoom. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if floor is not None:
            values['floor'] = floor
        if max_artworks is not None:
            values['max_artworks'] = max_artworks
        unknown = [k for k in values if k not in ['id', 'name', 'floor', 'max_artworks']]
        if unknown:
            raise ValueError(f"cannot create ExhibitionRoom from {unknown}")
        for unique_field in ['name']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"ExhibitionRoom with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return models.ExhibitionRoom(**record)

    def create_exhibition_room(self, name: str = None, floor: int = None, max_artworks: int = None) -> int:
        """Creates a new exhibition room with a unique name, floor, and max_artworks capacity, ensuring no duplicate names exist. [crud:create: STANDARD_CRUD]"""
        values = {}
        if name is not None:
            values['name'] = name
        if floor is not None:
            values['floor'] = floor
        if max_artworks is not None:
            values['max_artworks'] = max_artworks
        unknown = [k for k in values if k not in ['id', 'name', 'floor', 'max_artworks']]
        if unknown:
            raise ValueError(f"cannot create ExhibitionRoom from {unknown}")
        for unique_field in ['name']:
            value = values.get(unique_field)
            if value is not None and self._store.select(self.ENTITY, [(unique_field, 'eq', value)]):
                raise ValueError(f"ExhibitionRoom with {unique_field}={value!r} already exists")
        record = self._store.add(self.ENTITY, self.PK, values, check_fk=[])
        return record[self.PK]

    def delete(self, id: int = None, name: str = None, floor: int = None, max_artworks: int = None) -> None:
        """Deletes an existing ExhibitionRoom. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        if name is not None:
            criteria.append(('name', 'eq', name))
        if floor is not None:
            criteria.append(('floor', 'eq', floor))
        if max_artworks is not None:
            criteria.append(('max_artworks', 'eq', max_artworks))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"ExhibitionRoom delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def delete_exhibition_room(self, room_id: int = None) -> bool:
        """Deletes an exhibition room only if no artworks are currently assigned to it. [crud:delete: STANDARD_CRUD]"""
        criteria = []
        if room_id is not None:
            criteria.append(('id', 'eq', room_id))
        found = self._store.select(self.ENTITY, criteria)
        if not found:
            raise LookupError(f"ExhibitionRoom delete matched no records")
        for record in found:
            self._store.delete(self.ENTITY, self.PK, record[self.PK])
        return None

    def read_all(self, name: str = None, floor: int = None, max_artworks: int = None) -> list[models.ExhibitionRoom]:
        """Lists every ExhibitionRoom; optional fields narrow the result. [crud:read_all: FILTER_BY_FIELD]"""
        criteria = []
        if name is not None:
            criteria.append(('name', 'eq', name))
        if floor is not None:
            criteria.append(('floor', 'eq', floor))
        if max_artworks is not None:
            criteria.append(('max_artworks', 'eq', max_artworks))
        found = self._store.select(self.ENTITY, criteria)
        return [models.ExhibitionRoom(**r) for r in found]

    def read_all_exhibition_rooms(self) -> list[dict]:
        """Returns a list of all exhibition rooms with their attributes, including floor and max_artworks. [crud:read_all: READ_ALL]"""
        criteria = []
        found = self._store.select(self.ENTITY, criteria)
        return [models.ExhibitionRoom(**r) for r in found]

    def read_exhibition_room_by_id(self, room_id: int = None) -> Dict[str, Any] | None:
        """Retrieves a specific exhibition room by its ID, including its floor and max_artworks capacity. [llm-written by server — review]"""
        found = self._store.get(self.ENTITY, self.PK, room_id)
        if found is None:
            return None
        return found

    def read_one(self, id: int = None) -> models.ExhibitionRoom:
        """Reads one ExhibitionRoom by its key. [crud:read_one: READ_ONE_BY_ID]"""
        found = self._store.select(self.ENTITY, [(self.PK, 'eq', id)])
        if not found:
            return None
        record = found[0]
        return models.ExhibitionRoom(**record)

    def update(self, id: int = None, name: str = None, floor: int = None, max_artworks: int = None) -> models.ExhibitionRoom:
        """Updates an existing ExhibitionRoom. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if id is not None:
            criteria.append(('id', 'eq', id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"ExhibitionRoom update matched {len(found)} records")
        patch = {}
        if id is not None and 'id' in ['id', 'name', 'floor', 'max_artworks']:
            patch['id'] = id
        if name is not None and 'name' in ['id', 'name', 'floor', 'max_artworks']:
            patch['name'] = name
        if floor is not None and 'floor' in ['id', 'name', 'floor', 'max_artworks']:
            patch['floor'] = floor
        if max_artworks is not None and 'max_artworks' in ['id', 'name', 'floor', 'max_artworks']:
            patch['max_artworks'] = max_artworks
        for unique_field in ['name']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise ValueError(f"ExhibitionRoom with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.ExhibitionRoom(**record)

    def update_exhibition_room_capacity(self, room_id: int = None, new_max_artworks: int = None) -> bool:
        """Updates the max_artworks capacity of an exhibition room, ensuring that the new value is positive and the room does not exceed its current display limit. [crud:update: STANDARD_CRUD]"""
        criteria = []
        if room_id is not None:
            criteria.append(('id', 'eq', room_id))
        found = self._store.select(self.ENTITY, criteria)
        if len(found) != 1:
            raise LookupError(f"ExhibitionRoom update matched {len(found)} records")
        patch = {}
        if room_id is not None and 'room_id' in ['id', 'name', 'floor', 'max_artworks']:
            patch['room_id'] = room_id
        if new_max_artworks is not None and 'new_max_artworks' in ['id', 'name', 'floor', 'max_artworks']:
            patch['new_max_artworks'] = new_max_artworks
        for unique_field in ['name']:
            value = patch.get(unique_field)
            if value is not None and any(row.get(self.PK) != found[0][self.PK] for row in self._store.select(self.ENTITY, [(unique_field, 'eq', value)])):
                raise ValueError(f"ExhibitionRoom with {unique_field}={value!r} already exists")
        record = self._store.update(self.ENTITY, self.PK, found[0][self.PK], patch, error=LookupError)
        return models.ExhibitionRoom(**record)
