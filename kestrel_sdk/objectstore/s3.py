"""Amazon S3 backend for the ObjectStore contract (extra ``[s3]``).

The version is the object's ETag. S3 derives a single-part upload's ETag from
its bytes, so rewriting identical bytes keeps the version and storing earlier
bytes again brings back their version. Conditional writes use
``If-None-Match: *`` for ``save_if_absent`` and ``If-Match`` with the expected
ETag for ``write_if_version_matches``. S3 answers a missing bucket on
``head``/``stat`` the same way as a missing object.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from types import ModuleType
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import parse_qs, quote, urlsplit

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
    from botocore.client import BaseClient

_BACKEND = "S3ObjectStore"

_SIGV4_SIGNATURE = "X-Amz-Signature"
"""The query parameter that carries a Signature Version 4 presigned URL's signature."""

_DELETE_BATCH = 1000
"""The most keys one S3 DeleteObjects request accepts."""

_MISSING = frozenset({"NoSuchKey", "404"})
"""GetObject reports ``NoSuchKey``; HeadObject has no body, so only ``404``."""

_REFUSED_IF_ABSENT = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})
_REFUSED_IF_MATCH = frozenset({"PreconditionFailed", "ConditionalRequestConflict", "NoSuchKey"})
"""A concurrent conditional write (409) also leaves this call's bytes unstored."""


@dataclass(frozen=True, slots=True)
class _Library:
    boto3: ModuleType
    config: ModuleType
    exceptions: ModuleType


def _load_library() -> _Library:
    try:
        import boto3
        import botocore.config as config
        import botocore.exceptions as exceptions
    except ImportError as error:
        raise MissingExtraError(
            backend=_BACKEND, extra="s3", library="boto3", missing_module=error.name
        ) from error
    return _Library(boto3=boto3, config=config, exceptions=exceptions)


class S3ObjectStore(ObjectStoreBase):
    """An ObjectStore over one S3 bucket.

    ``client`` is a boto3 S3 client. It defaults to ``boto3.client("s3")``
    with boto3's own credential and region resolution and Signature Version 4.
    An injected client must also be configured with
    ``signature_version="s3v4"``: botocore otherwise presigns S3 URLs with the
    deprecated Signature Version 2, which newer buckets reject, and
    ``presigned_url`` refuses to return such a URL. ``durable_url`` is the
    path-style URL on the client's endpoint.
    """

    versions_unique_per_write: ClassVar[bool] = False
    """The ETag is derived from the bytes, so storing earlier bytes again restores their version.

    ``PutObject``'s ``If-Match`` compares only ETags, so bucket versioning's
    per-write ``VersionId`` cannot be the condition.
    """

    def __init__(self, bucket: str | None, *, client: BaseClient | None = None) -> None:
        self._bucket = require_bucket(bucket, backend=_BACKEND)
        library = _load_library()
        self._client_error = library.exceptions.ClientError
        if client is None:
            client = library.boto3.client("s3", config=library.config.Config(signature_version="s3v4"))
        self._client = client

    @property
    def bucket(self) -> str:
        return self._bucket

    def _load(self, key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except self._client_error as error:
            if _error_code(error) in _MISSING:
                raise ObjectNotFoundError(key) from error
            raise
        body = response["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def _head(self, key: str) -> ObjectStat | None:
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key)
        except self._client_error as error:
            if _error_code(error) in _MISSING:
                return None
            raise
        return ObjectStat(
            version=response["ETag"], size=response["ContentLength"], metadata=response.get("Metadata", {})
        )

    def _save(self, write: WriteRequest) -> ObjectStat:
        return self._put(write)

    def _save_if_absent(self, write: WriteRequest) -> ObjectStat:
        try:
            return self._put(write, IfNoneMatch="*")
        except self._client_error as error:
            if _error_code(error) in _REFUSED_IF_ABSENT:
                raise ObjectAlreadyExistsError(write.key) from error
            raise

    def _write_if_version_matches(self, write: WriteRequest, expected_version: str) -> ObjectStat:
        try:
            return self._put(write, IfMatch=expected_version)
        except self._client_error as error:
            if _error_code(error) in _REFUSED_IF_MATCH:
                raise VersionMismatchError(write.key, expected_version) from error
            raise

    def _delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=key)

    def _list_keys(self, prefix: str) -> Iterator[str]:
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
            for item in page.get("Contents", ()):
                yield item["Key"]

    def _delete_prefix(self, prefix: str) -> int:
        deleted = 0
        batch: list[str] = []
        for key in self._list_keys(prefix):
            batch.append(key)
            if len(batch) == _DELETE_BATCH:
                deleted += self._delete_batch(prefix, batch)
                batch = []
        if batch:
            deleted += self._delete_batch(prefix, batch)
        return deleted

    def _delete_batch(self, prefix: str, keys: list[str]) -> int:
        response = self._client.delete_objects(
            Bucket=self._bucket,
            Delete={"Objects": [{"Key": key} for key in keys], "Quiet": True},
        )
        errors = response.get("Errors", ())
        if errors:
            raise ObjectStoreError(
                f"S3 did not delete {len(errors)} of {len(keys)} objects under prefix {prefix!r}; "
                f"first error code {errors[0].get('Code')!r}"
            )
        return len(keys)

    def _presigned_url(self, key: str, expires_in_seconds: int) -> str:
        url = self._client.generate_presigned_url(
            "get_object", Params={"Bucket": self._bucket, "Key": key}, ExpiresIn=expires_in_seconds
        )
        if _SIGV4_SIGNATURE not in parse_qs(urlsplit(url).query):
            raise ObjectStoreError(
                f"{_BACKEND} presigned a URL without Signature Version 4; configure its S3 client "
                "with botocore.config.Config(signature_version='s3v4')"
            )
        return url

    def _durable_url(self, key: str) -> str:
        endpoint = self._client.meta.endpoint_url.rstrip("/")
        return f"{endpoint}/{quote(self._bucket, safe='')}/{quote(key, safe='/~')}"

    def _put(self, write: WriteRequest, **conditions: str) -> ObjectStat:
        response = self._client.put_object(
            Bucket=self._bucket,
            Key=write.key,
            Body=write.data,
            ContentType=write.content_type,
            Metadata=dict(write.metadata),
            **conditions,
        )
        return write.stat(response["ETag"])


def _error_code(error: Any) -> str | None:
    return error.response.get("Error", {}).get("Code")
