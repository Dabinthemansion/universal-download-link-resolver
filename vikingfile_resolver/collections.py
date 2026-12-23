"""Named download collections with local save, restore and JSON import/export."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .download_managers.base import ManagerError, validate_download_url
from .duplicates import url_fingerprint
from .queue_models import (
    AUTO_MANAGER,
    MANAGER_NAMES,
    PRIORITY_ORDER,
)
from .queue_store import queue_data_dir

log = logging.getLogger(__name__)

COLLECTIONS_VERSION = 1
MAX_COLLECTIONS = 100
MAX_COLLECTION_ITEMS = 500
MAX_IMPORT_BYTES = 2 * 1024 * 1024


class CollectionError(Exception):
    """A user-facing collection problem with an optional hint."""

    def __init__(self, message: str, *, hint: str | None = None, code: str = "collection_error"):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.code = code


def _clean_name(value: object, limit: int = 80) -> str:
    return " ".join(str(value or "").split())[:limit]


def _clean_item(
    url: object,
    *,
    manager_id: object = AUTO_MANAGER,
    priority: object = "Normal",
    name: object = "",
) -> dict[str, str]:
    try:
        checked = validate_download_url(str(url or ""))
    except ManagerError as exc:
        raise CollectionError(
            "A collection link is not valid.",
            hint=exc.message,
            code="bad_url",
        ) from exc
    manager = str(manager_id or AUTO_MANAGER).strip().lower()
    if manager not in MANAGER_NAMES and manager != AUTO_MANAGER:
        manager = AUTO_MANAGER
    chosen_priority = str(priority or "Normal").strip()
    if chosen_priority not in PRIORITY_ORDER:
        chosen_priority = "Normal"
    return {
        "url": checked,
        "manager_id": manager,
        "priority": chosen_priority,
        "name": _clean_name(name, 120),
    }


def clean_collection_urls(text: str) -> list[str]:
    """Parse pasted text into validated, unique HTTP(S) links."""
    urls: list[str] = []
    seen: set[str] = set()
    for line in str(text or "").splitlines():
        for part in line.split():
            try:
                checked = validate_download_url(part)
            except ManagerError as exc:
                raise CollectionError(
                    f"One link is not valid: {exc.message}",
                    hint="Use one http:// or https:// link per line, without a username or password.",
                    code="bad_url",
                ) from exc
            key = url_fingerprint(checked) or checked
            if key not in seen:
                seen.add(key)
                urls.append(checked)
    return urls


@dataclass
class CollectionItem:
    url: str
    manager_id: str = AUTO_MANAGER
    priority: str = "Normal"
    name: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "url": self.url,
            "manager_id": self.manager_id,
            "priority": self.priority,
            "name": self.name,
        }

    @classmethod
    def from_dict(cls, data: object) -> "CollectionItem":
        raw = data if isinstance(data, dict) else {}
        cleaned = _clean_item(
            raw.get("url"),
            manager_id=raw.get("manager_id"),
            priority=raw.get("priority"),
            name=raw.get("name"),
        )
        return cls(**cleaned)


@dataclass
class DownloadCollection:
    id: str
    name: str
    items: list[CollectionItem] = field(default_factory=list)
    description: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "items": [item.to_dict() for item in self.items],
        }

    @classmethod
    def from_dict(cls, data: object) -> "DownloadCollection":
        raw = data if isinstance(data, dict) else {}
        name = _clean_name(raw.get("name"))
        if not name:
            raise CollectionError("A collection needs a name.", code="bad_name")
        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            raise CollectionError("A collection needs a list of links.", code="bad_items")
        if len(raw_items) > MAX_COLLECTION_ITEMS:
            raise CollectionError(
                f"A collection can hold at most {MAX_COLLECTION_ITEMS} links.",
                code="too_many_items",
            )
        items: list[CollectionItem] = []
        seen: set[str] = set()
        for raw_item in raw_items:
            item = CollectionItem.from_dict(raw_item)
            key = url_fingerprint(item.url) or item.url
            if key not in seen:
                seen.add(key)
                items.append(item)
        if not items:
            raise CollectionError(
                "A collection needs at least one link.",
                hint="Paste one or more authorized http:// or https:// links.",
                code="empty_collection",
            )

        def timestamp(key: str) -> float:
            value = raw.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return time.time()
            number = float(value)
            return number if number > 0 else time.time()

        collection_id = _clean_name(raw.get("id"), 40) or uuid.uuid4().hex[:12]
        return cls(
            id=collection_id,
            name=name,
            description=_clean_name(raw.get("description"), 240),
            created_at=timestamp("created_at"),
            updated_at=timestamp("updated_at"),
            items=items,
        )


def parse_collections_payload(payload: object) -> list[DownloadCollection]:
    """Validate an exported JSON payload and return collections."""
    if isinstance(payload, dict) and "collections" in payload:
        raw_list = payload.get("collections")
    elif isinstance(payload, dict) and "items" in payload:
        raw_list = [payload]
    elif isinstance(payload, list):
        raw_list = payload
    else:
        raw_list = None
    if not isinstance(raw_list, list):
        raise CollectionError(
            "That file is not a collection export.",
            hint="Choose a JSON file exported by the Download Tools page.",
            code="bad_format",
        )
    if len(raw_list) > MAX_COLLECTIONS:
        raise CollectionError(
            f"The file holds more than {MAX_COLLECTIONS} collections.",
            code="too_many_collections",
        )
    collections: list[DownloadCollection] = []
    for raw in raw_list:
        collections.append(DownloadCollection.from_dict(raw))
    if not collections:
        raise CollectionError("The import file has no collections.", code="empty_import")
    return collections


class CollectionStore:
    """Atomic local storage for collections.json."""

    def __init__(self, root: str | os.PathLike[str] | None = None) -> None:
        self.root = Path(root) if root is not None else queue_data_dir()
        self.path = self.root / "collections.json"
        self.collections: list[DownloadCollection] = []
        self.load()

    def _read(self) -> list[DownloadCollection]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError:
            log.warning("Collections file could not be read; starting empty.")
            return []
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            log.warning("Collections file is not valid JSON; ignoring it.")
            return []
        if not isinstance(payload, dict):
            return []
        raw_list = payload.get("collections")
        if not isinstance(raw_list, list):
            return []
        collections: list[DownloadCollection] = []
        seen: set[str] = set()
        for raw in raw_list[:MAX_COLLECTIONS]:
            try:
                collection = DownloadCollection.from_dict(raw)
            except CollectionError:
                continue
            if collection.id in seen:
                collection.id = uuid.uuid4().hex[:12]
            seen.add(collection.id)
            collections.append(collection)
        return collections

    def load(self) -> list[DownloadCollection]:
        self.collections = self._read()
        return list(self.collections)

    def _atomic_write(self, path: Path, payload: object) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(payload, ensure_ascii=False, indent=1)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, path)
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise CollectionError(
                "The collection file could not be saved.",
                hint="Check that the local app data folder and the export folder are writable.",
                code="write_failed",
            ) from exc

    def _save(self) -> None:
        payload = {
            "version": COLLECTIONS_VERSION,
            "collections": [collection.to_dict() for collection in self.collections[:MAX_COLLECTIONS]],
        }
        self._atomic_write(self.path, payload)

    def get(self, collection_id: str) -> DownloadCollection | None:
        wanted = str(collection_id or "")
        for collection in self.collections:
            if collection.id == wanted:
                return collection
        return None

    def create(
        self,
        name: str,
        urls: Sequence[str] | str = (),
        *,
        items: Sequence[CollectionItem] | None = None,
        description: str = "",
    ) -> DownloadCollection:
        clean_name = _clean_name(name)
        if not clean_name:
            raise CollectionError(
                "Enter a collection name first.",
                hint="For example: Project files or Weekend videos.",
                code="bad_name",
            )
        if len(self.collections) >= MAX_COLLECTIONS:
            raise CollectionError(
                f"You can keep at most {MAX_COLLECTIONS} collections. Delete one first.",
                code="too_many_collections",
            )
        parsed_items: list[CollectionItem] = []
        seen: set[str] = set()
        if items is None:
            if isinstance(urls, str):
                url_list = clean_collection_urls(urls)
            else:
                url_list = []
                for raw in urls:
                    try:
                        checked = validate_download_url(str(raw))
                    except ManagerError as exc:
                        raise CollectionError(
                            f"One link is not valid: {exc.message}",
                            code="bad_url",
                        ) from exc
                    url_list.append(checked)
            items = [CollectionItem(url=url) for url in url_list]
        else:
            items = [
                CollectionItem.from_dict(item.to_dict() if isinstance(item, CollectionItem) else item)
                for item in items
            ]
        for item in items:
            if len(parsed_items) >= MAX_COLLECTION_ITEMS:
                raise CollectionError(
                    f"A collection can hold at most {MAX_COLLECTION_ITEMS} links.",
                    code="too_many_items",
                )
            key = url_fingerprint(item.url) or item.url
            if key in seen:
                continue
            seen.add(key)
            parsed_items.append(item)
        if not parsed_items:
            raise CollectionError(
                "Add at least one valid link to the collection.",
                hint="Paste one http:// or https:// link per line.",
                code="empty_collection",
            )
        now = time.time()
        collection = DownloadCollection(
            id=uuid.uuid4().hex[:12],
            name=clean_name,
            description=_clean_name(description, 240),
            created_at=now,
            updated_at=now,
            items=parsed_items,
        )
        self.collections.insert(0, collection)
        self._save()
        return collection

    def delete(self, collection_id: str) -> bool:
        wanted = str(collection_id or "")
        before = len(self.collections)
        self.collections = [collection for collection in self.collections if collection.id != wanted]
        if len(self.collections) == before:
            return False
        self._save()
        return True

    def export_payload(self, collection_id: str | None = None) -> dict[str, object]:
        if collection_id is not None:
            collection = self.get(collection_id)
            if collection is None:
                raise CollectionError("The collection no longer exists.", code="not_found")
            chosen = [collection]
        else:
            chosen = list(self.collections)
        if not chosen:
            raise CollectionError("There are no collections to export.", code="empty_export")
        return {
            "version": COLLECTIONS_VERSION,
            "exported_at": time.time(),
            "collections": [collection.to_dict() for collection in chosen],
        }

    def export_file(self, path: str | os.PathLike[str], collection_id: str | None = None) -> Path:
        target = Path(path)
        self._atomic_write(target, self.export_payload(collection_id))
        return target

    def import_payload(self, payload: object) -> list[DownloadCollection]:
        incoming = parse_collections_payload(payload)
        if len(self.collections) + len(incoming) > MAX_COLLECTIONS:
            raise CollectionError(
                f"You can keep at most {MAX_COLLECTIONS} collections. Delete one first.",
                code="too_many_collections",
            )
        imported: list[DownloadCollection] = []
        existing_ids = {collection.id for collection in self.collections}
        for collection in incoming:
            if collection.id in existing_ids:
                collection.id = uuid.uuid4().hex[:12]
            existing_ids.add(collection.id)
            collection.updated_at = time.time()
            imported.append(collection)
        # Preserve the previous newest-first order: each imported collection was
        # inserted at the front in sequence.
        previous = self.collections
        self.collections = list(reversed(imported)) + list(previous)
        try:
            self._save()
        except Exception:
            self.collections = previous
            raise
        return imported

    def import_file(self, path: str | os.PathLike[str]) -> list[DownloadCollection]:
        source = Path(path)
        try:
            size = source.stat().st_size
        except OSError as exc:
            raise CollectionError(
                "The collection file could not be opened.",
                hint="Check the path and try again.",
                code="read_failed",
            ) from exc
        if size > MAX_IMPORT_BYTES:
            raise CollectionError(
                "The collection file is too large to import.",
                hint="Collection files must be 2 MiB or smaller.",
                code="too_large",
            )
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise CollectionError(
                "The collection file is not valid JSON.",
                hint="Choose a JSON file exported by Download Tools.",
                code="bad_json",
            ) from exc
        return self.import_payload(payload)


__all__ = [
    "COLLECTIONS_VERSION",
    "CollectionError",
    "CollectionItem",
    "CollectionStore",
    "DownloadCollection",
    "MAX_COLLECTIONS",
    "MAX_COLLECTION_ITEMS",
    "MAX_IMPORT_BYTES",
    "clean_collection_urls",
    "parse_collections_payload",
]
