"""Google Cloud Storage backend for the ObjectStore contract (extra ``[gcs]``).

The version is the object's generation, as a decimal string. Conditional
writes use ``ifGenerationMatch``: ``0`` for ``save_if_absent``, the expected
generation for ``write_if_version_matches``. GCS answers a missing bucket on
read and on delete the same way as a missing object.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from types import ModuleType
from typing import TYPE_CHECKING, ClassVar

from ._base import ObjectStoreBase, WriteRequest
from ._validation import require_bucket
from .errors import (
    MissingExtraError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStoreError,
    VersionMismatchError,
)
from .models import ObjectStat

if TYPE_CHECKING:
    from google.cloud.storage import Blob, Client

_BACKEND = "GCSObjectStore"


@dataclass(frozen=True, slots=True)
class _Library:
    storage: ModuleType
    exceptions: ModuleType


def _load_library() -> _Library:
    try:
        import google.api_core.exceptions as exceptions
        import google.cloud.storage as storage
    except ImportError as error:
        raise MissingExtraError(
            backend=_BACKEND, extra="gcs", library="google-cloud-storage", missing_module=error.name
        ) from error
    return _Library(storage=storage, exceptions=exceptions)


class GCSObjectStore(ObjectStoreBase):
    """An ObjectStore over one GCS bucket.

    ``client`` defaults to ``google.cloud.storage.Client()`` with Application
    Default Credentials. ``presigned_url`` signs a V4 URL with the client's
    credentials, which must be able to sign (a service account key, or
    impersonated credentials that sign through IAM).
    """

    versions_unique_per_write: ClassVar[bool] = True
    """Every write, even of the same bytes, makes a new generation."""

    def __init__(self, bucket: str | None, *, client: Client | None = None) -> None:
        self._bucket_name = require_bucket(bucket, backend=_BACKEND)
        library = _load_library()
        self._not_found = library.exceptions.NotFound
        self._precondition_failed = library.exceptions.PreconditionFailed
        self._client = client if client is not None else library.storage.Client()
        self._bucket = self._client.bucket(self._bucket_name)

    @property
    def bucket(self) -> str:
        return self._bucket_name

    def _load(self, key: str) -> bytes:
        try:
            return self._bucket.blob(key).download_as_bytes()
        except self._not_found as error:
            raise ObjectNotFoundError(key) from error

    def _head(self, key: str) -> ObjectStat | None:
        blob = self._bucket.get_blob(key)
        return None if blob is None else _stat(blob)

    def _save(self, write: WriteRequest) -> ObjectStat:
        return self._upload(write, if_generation_match=None)

    def _save_if_absent(self, write: WriteRequest) -> ObjectStat:
        try:
            return self._upload(write, if_generation_match=0)
        except self._precondition_failed as error:
            raise ObjectAlreadyExistsError(write.key) from error

    def _write_if_version_matches(self, write: WriteRequest, expected_version: str) -> ObjectStat:
        generation = _generation(expected_version)
        if generation is None:
            # No GCS object is ever at a version that is not a generation.
            raise VersionMismatchError(write.key, expected_version)
        try:
            return self._upload(write, if_generation_match=generation)
        except self._precondition_failed as error:
            raise VersionMismatchError(write.key, expected_version) from error

    def _delete(self, key: str) -> None:
        try:
            self._bucket.blob(key).delete()
        except self._not_found:
            return

    def _list_keys(self, prefix: str) -> Iterator[str]:
        for blob in self._client.list_blobs(self._bucket, prefix=prefix):
            yield blob.name

    def _presigned_url(self, key: str, expires_in_seconds: int) -> str:
        return self._bucket.blob(key).generate_signed_url(
            version="v4", expiration=timedelta(seconds=expires_in_seconds), method="GET"
        )

    def _durable_url(self, key: str) -> str:
        return self._bucket.blob(key).public_url

    def _upload(self, write: WriteRequest, *, if_generation_match: int | None) -> ObjectStat:
        blob = self._bucket.blob(write.key)
        blob.metadata = dict(write.metadata)
        blob.upload_from_string(
            write.data, content_type=write.content_type, if_generation_match=if_generation_match
        )
        return _stat(blob)


def _stat(blob: Blob) -> ObjectStat:
    generation = blob.generation
    if type(generation) is not int:
        raise ObjectStoreError(f"GCS reported no generation for object {blob.name!r}")
    return ObjectStat(version=str(generation), size=blob.size, metadata=blob.metadata or {})


def _generation(version: str) -> int | None:
    """The generation a version names, or ``None`` if it names none."""
    if not (version.isascii() and version.isdigit()) or version.startswith("0"):
        return None
    return int(version)
