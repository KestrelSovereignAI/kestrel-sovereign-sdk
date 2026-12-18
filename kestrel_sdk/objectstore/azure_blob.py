"""Azure Blob Storage backend for the ObjectStore contract (extra ``[azure]``).

The bucket is a blob container and the version is the blob's ETag. Conditional
writes use ``If-None-Match: *`` for ``save_if_absent`` and ``If-Match`` with
the expected ETag for ``write_if_version_matches``.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import ModuleType
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import urlsplit, urlunsplit

from ._base import ObjectStoreBase, WriteRequest
from ._validation import MAX_PRESIGNED_LIFETIME, require_bucket
from .errors import (
    MissingExtraError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStoreError,
    VersionMismatchError,
)
from .models import ObjectStat

if TYPE_CHECKING:
    from azure.storage.blob import BlobClient, BlobServiceClient

_BACKEND = "AzureBlobObjectStore"

_BLOB_NOT_FOUND = "BlobNotFound"
_BLOB_ALREADY_EXISTS = "BlobAlreadyExists"
_CONDITION_NOT_MET = "ConditionNotMet"

_CLOCK_SKEW_MARGIN = timedelta(minutes=15)
"""How far this client's clock may run ahead of Azure's when signing with a token.

Azure checks a user delegation key's start and expiry against its own clock,
and refuses an expiry more than 7 days after it. The margin is Azure's own
advice for back-dating a SAS start time.
"""


@dataclass(frozen=True, slots=True)
class _Library:
    blob: ModuleType
    core: ModuleType
    credentials: ModuleType
    exceptions: ModuleType


def _load_library() -> _Library:
    try:
        import azure.core as core
        import azure.core.credentials as credentials
        import azure.core.exceptions as exceptions
        import azure.storage.blob as blob
    except ImportError as error:
        raise MissingExtraError(
            backend=_BACKEND, extra="azure", library="azure-storage-blob", missing_module=error.name
        ) from error
    return _Library(blob=blob, core=core, credentials=credentials, exceptions=exceptions)


class AzureBlobObjectStore(ObjectStoreBase):
    """An ObjectStore over one Azure blob container.

    ``service_client`` is a ``BlobServiceClient`` built with the caller's
    chosen credential; the base Azure library has no ambient default. For
    ``presigned_url`` a shared-key client signs a service SAS, and a token
    credential (for example a managed identity) signs a user delegation SAS,
    which requests a user delegation key from the service on each call.
    That key starts 15 minutes before signing, so a client clock up to 15
    minutes ahead of Azure's still signs a URL that works at once, and it
    lasts at most 7 days from that start: a URL asked for longer than 7 days
    less 15 minutes expires that early.
    """

    versions_unique_per_write: ClassVar[bool] = True
    """Every write, even of the same bytes, makes a new ETag."""

    def __init__(self, container: str | None, *, service_client: BlobServiceClient) -> None:
        self._container_name = require_bucket(container, backend=_BACKEND, noun="container")
        self._library = _load_library()
        if service_client is None:
            raise TypeError(f"{_BACKEND} needs a BlobServiceClient")
        self._service = service_client
        self._container = service_client.get_container_client(self._container_name)

    @property
    def container(self) -> str:
        return self._container_name

    def _load(self, key: str) -> bytes:
        try:
            return self._blob(key).download_blob().readall()
        except self._library.exceptions.ResourceNotFoundError as error:
            if _error_code(error) == _BLOB_NOT_FOUND:
                raise ObjectNotFoundError(key) from error
            raise

    def _head(self, key: str) -> ObjectStat | None:
        try:
            properties = self._blob(key).get_blob_properties()
        except self._library.exceptions.ResourceNotFoundError as error:
            if _error_code(error) == _BLOB_NOT_FOUND:
                return None
            raise
        return ObjectStat(version=properties.etag, size=properties.size, metadata=properties.metadata)

    def _save(self, write: WriteRequest) -> ObjectStat:
        return self._upload(write)

    def _save_if_absent(self, write: WriteRequest) -> ObjectStat:
        exceptions = self._library.exceptions
        try:
            return self._upload(write, match_condition=self._library.core.MatchConditions.IfMissing)
        except (exceptions.ResourceExistsError, exceptions.ResourceModifiedError) as error:
            if _error_code(error) in (_BLOB_ALREADY_EXISTS, _CONDITION_NOT_MET):
                raise ObjectAlreadyExistsError(write.key) from error
            raise

    def _write_if_version_matches(self, write: WriteRequest, expected_version: str) -> ObjectStat:
        exceptions = self._library.exceptions
        try:
            return self._upload(
                write,
                etag=expected_version,
                match_condition=self._library.core.MatchConditions.IfNotModified,
            )
        except (exceptions.ResourceModifiedError, exceptions.ResourceNotFoundError) as error:
            if _error_code(error) in (_CONDITION_NOT_MET, _BLOB_NOT_FOUND):
                raise VersionMismatchError(write.key, expected_version) from error
            raise

    def _delete(self, key: str) -> None:
        try:
            self._blob(key).delete_blob()
        except self._library.exceptions.ResourceNotFoundError as error:
            if _error_code(error) != _BLOB_NOT_FOUND:
                raise

    def _list_keys(self, prefix: str) -> Iterator[str]:
        yield from self._container.list_blob_names(name_starts_with=prefix)

    def _presigned_url(self, key: str, expires_in_seconds: int) -> str:
        blob = self._library.blob
        now = datetime.now(timezone.utc)
        expiry = now + timedelta(seconds=expires_in_seconds)
        signing: dict[str, object]
        credential = self._service.credential
        if isinstance(credential, self._library.credentials.TokenCredential):
            start = now - _CLOCK_SKEW_MARGIN
            expiry = min(expiry, start + MAX_PRESIGNED_LIFETIME)
            signing = {
                "user_delegation_key": self._service.get_user_delegation_key(
                    key_start_time=start, key_expiry_time=expiry
                )
            }
        elif getattr(credential, "account_key", None):
            signing = {"account_key": credential.account_key}
        else:
            raise ObjectStoreError(
                f"{_BACKEND} cannot sign a URL: its client has neither a shared key nor a token credential"
            )
        token = blob.generate_blob_sas(
            account_name=self._service.account_name,
            container_name=self._container_name,
            blob_name=key,
            permission=blob.BlobSasPermissions(read=True),
            expiry=expiry,
            **signing,
        )
        return f"{self._durable_url(key)}?{token}"

    def _durable_url(self, key: str) -> str:
        # A client authenticated by SAS carries it in its URL's query: drop it.
        scheme, netloc, path, _query, _fragment = urlsplit(self._blob(key).url)
        return urlunsplit((scheme, netloc, path, "", ""))

    def _upload(self, write: WriteRequest, **conditions: object) -> ObjectStat:
        response = self._blob(write.key).upload_blob(
            write.data,
            overwrite=True,
            metadata=dict(write.metadata),
            content_settings=self._library.blob.ContentSettings(content_type=write.content_type),
            **conditions,
        )
        return write.stat(response["etag"])

    def _blob(self, key: str) -> BlobClient:
        return self._container.get_blob_client(key)


def _error_code(error: Exception) -> str | None:
    """The storage error code Azure reported, such as ``BlobNotFound``."""
    return getattr(error, "error_code", None)
