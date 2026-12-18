"""The one place that validates ObjectStore calls before a backend runs them."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import ClassVar

from ._validation import (
    require_content_type,
    require_data,
    require_key,
    require_lifetime,
    require_metadata,
    require_prefix,
    require_version,
)
from .errors import ObjectNotFoundError
from .models import ObjectStat


@dataclass(frozen=True, slots=True)
class WriteRequest:
    """A validated write: the bytes, content type and metadata stored together."""

    key: str
    data: bytes
    content_type: str
    metadata: Mapping[str, str]

    def stat(self, version: str) -> ObjectStat:
        """The stat of this write once stored at ``version``."""
        return ObjectStat(version=version, size=len(self.data), metadata=self.metadata)


class ObjectStoreBase(ABC):
    """Implements ``ObjectStore`` over a backend's provider primitives.

    Public methods validate their arguments, then call the primitives below
    with valid keys only. A primitive maps the provider's answer for a
    contract condition to the named error and lets every other provider
    failure propagate unchanged.

    Each backend declares ``versions_unique_per_write`` itself; there is no
    default.
    """

    versions_unique_per_write: ClassVar[bool]

    def load(self, key: str) -> bytes:
        return self._load(require_key(key))

    def load_if_exists(self, key: str) -> bytes | None:
        key = require_key(key)
        try:
            return self._load(key)
        except ObjectNotFoundError:
            return None

    def save(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectStat:
        return self._save(_write_request(key, data, content_type, metadata))

    def save_if_absent(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectStat:
        return self._save_if_absent(_write_request(key, data, content_type, metadata))

    def write_if_version_matches(
        self,
        key: str,
        data: bytes,
        *,
        expected_version: str,
        content_type: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectStat:
        write = _write_request(key, data, content_type, metadata)
        return self._write_if_version_matches(write, require_version(expected_version))

    def delete(self, key: str) -> None:
        self._delete(require_key(key))

    def delete_prefix(self, prefix: str) -> int:
        return self._delete_prefix(require_prefix(prefix))

    def presigned_url(self, key: str, *, expires_in: timedelta) -> str:
        key = require_key(key)
        return self._presigned_url(key, require_lifetime(expires_in))

    def durable_url(self, key: str) -> str:
        return self._durable_url(require_key(key))

    def head(self, key: str) -> ObjectStat | None:
        return self._head(require_key(key))

    def stat(self, key: str) -> ObjectStat:
        key = require_key(key)
        found = self._head(key)
        if found is None:
            raise ObjectNotFoundError(key)
        return found

    def _delete_prefix(self, prefix: str) -> int:
        """Delete each listed object; a backend with a batch delete overrides this."""
        deleted = 0
        for key in self._list_keys(prefix):
            self._delete(key)
            deleted += 1
        return deleted

    @abstractmethod
    def _load(self, key: str) -> bytes:
        """Return the bytes, or raise ``ObjectNotFoundError``."""

    @abstractmethod
    def _head(self, key: str) -> ObjectStat | None:
        """Return the stat, or ``None`` when no object is stored."""

    @abstractmethod
    def _save(self, write: WriteRequest) -> ObjectStat:
        """Store unconditionally."""

    @abstractmethod
    def _save_if_absent(self, write: WriteRequest) -> ObjectStat:
        """Store only if absent, or raise ``ObjectAlreadyExistsError``."""

    @abstractmethod
    def _write_if_version_matches(self, write: WriteRequest, expected_version: str) -> ObjectStat:
        """Store only at ``expected_version``, or raise ``VersionMismatchError``."""

    @abstractmethod
    def _delete(self, key: str) -> None:
        """Remove the object; succeed when none is stored.

        Called with listed provider keys too, which may predate the key rules.
        """

    @abstractmethod
    def _list_keys(self, prefix: str) -> Iterator[str]:
        """Yield the provider keys that start with ``prefix``."""

    @abstractmethod
    def _presigned_url(self, key: str, expires_in_seconds: int) -> str:
        """Sign a GET URL valid for ``expires_in_seconds``."""

    @abstractmethod
    def _durable_url(self, key: str) -> str:
        """Return the object's credential-free URL."""


def _write_request(
    key: object, data: object, content_type: object, metadata: object
) -> WriteRequest:
    return WriteRequest(
        key=require_key(key),
        data=require_data(data),
        content_type=require_content_type(content_type),
        metadata=require_metadata(metadata),
    )
