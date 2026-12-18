"""In-memory stand-ins for GCS, Azure Blob and S3, for the ObjectStore contract suite.

GCS and Azure are faked at the client-library object level and raise the
libraries' real exception types with the codes the services (and their
emulators) report. S3 uses a real botocore client whose requests are answered
in memory through botocore's own ``before-call`` event, so parameter
validation, error parsing and URL signing are botocore's.
"""

from __future__ import annotations

import base64
import hashlib
import io
import itertools
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import cache
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import boto3
from azure.core import MatchConditions
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from azure.storage.blob import ContentSettings, StorageErrorCode, UserDelegationKey
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from botocore.response import StreamingBody
from google.api_core.exceptions import NotFound, PreconditionFailed


@dataclass
class StoredObject:
    data: bytes
    version: Any
    content_type: str
    metadata: dict[str, str]


# --- GCS -------------------------------------------------------------------


class FakeGCS:
    """GCS buckets in memory; generations increase on every write."""

    def __init__(self, *bucket_names: str) -> None:
        self.buckets: dict[str, dict[str, StoredObject]] = {name: {} for name in bucket_names}
        self.signed_urls: list[dict[str, Any]] = []
        self._generations = itertools.count(1_700_000_000_000_001)

    def client(self) -> FakeGCSClient:
        return FakeGCSClient(self)

    def next_generation(self) -> int:
        return next(self._generations)


class FakeGCSClient:
    api_endpoint = "https://storage.googleapis.com"

    def __init__(self, fake: FakeGCS) -> None:
        self.fake = fake

    def bucket(self, bucket_name: str) -> FakeGCSBucket:
        return FakeGCSBucket(self, bucket_name)

    def list_blobs(self, bucket_or_name: FakeGCSBucket | str, prefix: str | None = None):
        bucket = bucket_or_name if isinstance(bucket_or_name, FakeGCSBucket) else self.bucket(bucket_or_name)
        objects = bucket.objects()
        for name in sorted(objects, key=lambda key: key.encode("utf-8")):
            if name.startswith(prefix or ""):
                yield bucket.loaded_blob(name)


class FakeGCSBucket:
    def __init__(self, client: FakeGCSClient, name: str) -> None:
        self.client = client
        self.name = name

    def objects(self) -> dict[str, StoredObject]:
        try:
            return self.client.fake.buckets[self.name]
        except KeyError:
            raise NotFound(f"bucket {self.name} does not exist") from None

    def blob(self, blob_name: str) -> FakeGCSBlob:
        return FakeGCSBlob(self, blob_name)

    def get_blob(self, blob_name: str) -> FakeGCSBlob | None:
        # The real client answers None for a missing object or bucket.
        objects = self.client.fake.buckets.get(self.name, {})
        return self.loaded_blob(blob_name) if blob_name in objects else None

    def loaded_blob(self, name: str) -> FakeGCSBlob:
        blob = FakeGCSBlob(self, name)
        blob.load(self.objects()[name])
        return blob


class FakeGCSBlob:
    def __init__(self, bucket: FakeGCSBucket, name: str) -> None:
        self.bucket = bucket
        self.name = name
        self.metadata: dict[str, str] | None = None
        self.generation: int | None = None
        self.size: int | None = None
        self.content_type: str | None = None

    def load(self, stored: StoredObject) -> None:
        self.generation = stored.version
        self.size = len(stored.data)
        # Like GCS, an object stored without metadata reports None.
        self.metadata = dict(stored.metadata) or None
        self.content_type = stored.content_type

    def upload_from_string(
        self, data: bytes, content_type: str = "text/plain", if_generation_match: int | None = None
    ) -> None:
        objects = self.bucket.objects()
        current = objects.get(self.name)
        if if_generation_match is not None:
            if if_generation_match == 0 and current is not None:
                raise PreconditionFailed("object exists")
            if if_generation_match != 0 and (current is None or current.version != if_generation_match):
                raise PreconditionFailed("generation does not match")
        stored = StoredObject(
            data=bytes(data),
            version=self.bucket.client.fake.next_generation(),
            content_type=content_type,
            metadata=dict(self.metadata or {}),
        )
        objects[self.name] = stored
        self.load(stored)

    def download_as_bytes(self) -> bytes:
        try:
            return self.bucket.objects()[self.name].data
        except KeyError:
            raise NotFound(f"No such object: {self.bucket.name}/{self.name}") from None

    def delete(self) -> None:
        try:
            del self.bucket.objects()[self.name]
        except KeyError:
            raise NotFound(f"No such object: {self.bucket.name}/{self.name}") from None

    def generate_signed_url(self, *, version: str, expiration: timedelta, method: str) -> str:
        self.bucket.client.fake.signed_urls.append(
            {"key": self.name, "version": version, "expiration": expiration, "method": method}
        )
        seconds = int(expiration.total_seconds())
        return (
            f"{self.public_url}?X-Goog-Algorithm=GOOG4-RSA-SHA256"
            f"&X-Goog-Expires={seconds}&X-Goog-SignedHeaders=host&X-Goog-Signature=fake"
        )

    @property
    def public_url(self) -> str:
        return f"{self.bucket.client.api_endpoint}/{self.bucket.name}/{quote(self.name, safe='/~')}"


# --- Azure Blob --------------------------------------------------------------


def _azure_error(error_type: type[Exception], code: Any, message: str) -> Exception:
    """The exception the Azure SDK raises, with the storage error code it sets."""
    error = error_type(message=message)
    error.error_code = code
    return error


class FakeAzure:
    """Azure blob containers in memory; every write gets a new ETag.

    ``If-Match`` is matched as Azure matches it: ``*`` matches any blob and a
    ``,``-separated list matches each member. ``server_clock_behind`` sets
    how far the service's clock runs behind this process's; a user
    delegation key is checked against the service's clock.
    """

    ACCOUNT = "fakeaccount"
    ACCOUNT_KEY = base64.b64encode(b"fake-azure-account-key-material!").decode()
    DELEGATION_KEY_WINDOW = timedelta(days=7)
    """Azure refuses a delegation key's start or expiry more than 7 days from its own now."""

    def __init__(self, *container_names: str, server_clock_behind: timedelta = timedelta(0)) -> None:
        self.containers: dict[str, dict[str, StoredObject]] = {name: {} for name in container_names}
        self.delegation_key_requests: list[tuple[datetime, datetime]] = []
        self.server_clock_behind = server_clock_behind
        self._etags = itertools.count(1)

    def server_now(self) -> datetime:
        return datetime.now(timezone.utc) - self.server_clock_behind

    def service_client(self, credential: Any = None, *, url_query: str = "") -> FakeBlobServiceClient:
        if credential is None and not url_query:
            credential = SimpleNamespace(account_name=self.ACCOUNT, account_key=self.ACCOUNT_KEY)
        return FakeBlobServiceClient(self, credential, url_query)

    def next_etag(self) -> str:
        return f'"0x8DD{next(self._etags):012X}"'


class FakeBlobServiceClient:
    def __init__(self, fake: FakeAzure, credential: Any, url_query: str) -> None:
        self.fake = fake
        self.credential = credential
        self.account_name = fake.ACCOUNT
        self.url_query = url_query
        self.url = f"https://{fake.ACCOUNT}.blob.core.windows.net/"

    def get_container_client(self, container: str) -> FakeContainerClient:
        return FakeContainerClient(self, container)

    def get_user_delegation_key(self, key_start_time: datetime, key_expiry_time: datetime) -> UserDelegationKey:
        self.fake.delegation_key_requests.append((key_start_time, key_expiry_time))
        now, window = self.fake.server_now(), FakeAzure.DELEGATION_KEY_WINDOW
        if not all(abs(moment - now) <= window for moment in (key_start_time, key_expiry_time)):
            error = HttpResponseError(message="key start or expiry is not within seven days of the current time")
            error.status_code = 400
            raise error
        key = UserDelegationKey()
        key.signed_oid = "00000000-0000-0000-0000-000000000001"
        key.signed_tid = "00000000-0000-0000-0000-000000000002"
        key.signed_start = key_start_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        key.signed_expiry = key_expiry_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        key.signed_service = "b"
        key.signed_version = "2025-01-05"
        key.value = base64.b64encode(b"fake-user-delegation-key-value!!").decode()
        return key


class FakeContainerClient:
    def __init__(self, service: FakeBlobServiceClient, name: str) -> None:
        self.service = service
        self.container_name = name

    def blobs(self) -> dict[str, StoredObject]:
        try:
            return self.service.fake.containers[self.container_name]
        except KeyError:
            raise _azure_error(ResourceNotFoundError, "ContainerNotFound", "container not found") from None

    def get_blob_client(self, blob: str) -> FakeBlobClient:
        return FakeBlobClient(self, blob)

    def list_blob_names(self, name_starts_with: str | None = None):
        names = sorted(self.blobs())
        return iter([name for name in names if name.startswith(name_starts_with or "")])


def _if_match(condition: str | None, current: StoredObject | None) -> bool:
    """Whether an ``If-Match`` header value admits the stored blob, as Azure decides."""
    if current is None or condition is None:
        return False
    return any(tag.strip() in ("*", current.version) for tag in condition.split(","))


class FakeBlobClient:
    def __init__(self, container: FakeContainerClient, name: str) -> None:
        self.container = container
        self.blob_name = name

    @property
    def url(self) -> str:
        service = self.container.service
        url = f"{service.url}{self.container.container_name}/{quote(self.blob_name, safe='~/')}"
        return f"{url}?{service.url_query}" if service.url_query else url

    def _stored(self) -> StoredObject:
        try:
            return self.container.blobs()[self.blob_name]
        except KeyError:
            raise _azure_error(ResourceNotFoundError, "BlobNotFound", "blob not found") from None

    def upload_blob(
        self,
        data: bytes,
        *,
        overwrite: bool,
        metadata: dict[str, str],
        content_settings: ContentSettings,
        etag: str | None = None,
        match_condition: MatchConditions | None = None,
    ) -> dict[str, Any]:
        blobs = self.container.blobs()
        current = blobs.get(self.blob_name)
        exists_refused = (match_condition is MatchConditions.IfMissing or not overwrite) and current is not None
        if exists_refused:
            raise _azure_error(ResourceExistsError, "BlobAlreadyExists", "blob already exists")
        if match_condition is MatchConditions.IfNotModified and not _if_match(etag, current):
            raise _azure_error(ResourceModifiedError, StorageErrorCode.CONDITION_NOT_MET, "condition not met")
        stored = StoredObject(
            data=bytes(data),
            version=self.container.service.fake.next_etag(),
            content_type=content_settings.content_type,
            metadata=dict(metadata),
        )
        blobs[self.blob_name] = stored
        return {"etag": stored.version, "last_modified": datetime.now()}

    def download_blob(self) -> SimpleNamespace:
        data = self._stored().data
        return SimpleNamespace(readall=lambda: data)

    def get_blob_properties(self) -> SimpleNamespace:
        stored = self._stored()
        return SimpleNamespace(etag=stored.version, size=len(stored.data), metadata=dict(stored.metadata))

    def delete_blob(self) -> None:
        self._stored()
        del self.container.blobs()[self.blob_name]


# --- S3 ------------------------------------------------------------------------

_HERMETIC_AWS_ENVIRONMENT = {
    "AWS_CONFIG_FILE": os.devnull,
    "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
}
_AMBIENT_AWS_VARIABLES = (
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_ENDPOINT_URL",
    "AWS_ENDPOINT_URL_S3",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_S3_ADDRESSING_STYLE",
)


def isolate_aws_environment(monkeypatch: Any) -> None:
    """Keep the developer's AWS configuration out of a test's boto3 client."""
    for name in _AMBIENT_AWS_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name, value in _HERMETIC_AWS_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


@cache
def _shared_session() -> boto3.session.Session:
    """One session for every fake client, so botocore loads the S3 model once.

    Created inside a test's isolated environment, with explicit credentials
    and region, so no developer configuration reaches it.
    """
    return boto3.session.Session(
        aws_access_key_id="AKIAFAKEFAKEFAKEFAKE",
        aws_secret_access_key="fake-secret",
        region_name="us-east-1",
    )


@dataclass
class FakeS3:
    """S3 buckets in memory behind a real botocore client.

    ETags are the MD5 of the bytes, as S3 reports for single-part uploads.
    """

    buckets: dict[str, dict[str, StoredObject]]
    page_size: int = 1000
    refuse_delete: set[str] = field(default_factory=set)
    fail_next: dict[str, tuple[int, str]] = field(default_factory=dict)
    """Operation name to the (status, code) error its next call answers, once."""
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    @classmethod
    def with_buckets(cls, *names: str, page_size: int = 1000) -> FakeS3:
        return cls(buckets={name: {} for name in names}, page_size=page_size)

    def client(self, *, endpoint_url: str | None = None, signature_version: str | None = "s3v4") -> Any:
        """A real client answered by this fake, configured as S3ObjectStore requires."""
        config = Config(signature_version=signature_version) if signature_version else None
        client = _shared_session().client("s3", endpoint_url=endpoint_url, config=config)
        client.meta.events.register("before-parameter-build.s3.*", self._capture)
        client.meta.events.register("before-call.s3.*", self._respond)
        return client

    def _capture(self, params: dict[str, Any], context: dict[str, Any], **_: Any) -> None:
        context["fake_s3_params"] = dict(params)

    def _respond(self, model: Any, context: dict[str, Any], **_: Any) -> tuple[AWSResponse, dict[str, Any]]:
        params = context["fake_s3_params"]
        self.calls.append((model.name, params))
        try:
            operation = getattr(self, f"_{model.name}")
        except AttributeError:
            raise AssertionError(f"FakeS3 does not implement {model.name}") from None
        failure = self.fail_next.pop(model.name, None)
        status, parsed = self._error(*failure) if failure else operation(params)
        parsed.setdefault("ResponseMetadata", {"HTTPStatusCode": status, "HTTPHeaders": {}})
        return AWSResponse("https://fake-s3.invalid", status, {}, None), parsed

    def _objects(self, bucket: str) -> dict[str, StoredObject] | None:
        return self.buckets.get(bucket)

    @staticmethod
    def _error(status: int, code: str) -> tuple[int, dict[str, Any]]:
        return status, {"Error": {"Code": code, "Message": code}}

    def _PutObject(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        objects = self._objects(params["Bucket"])
        if objects is None:
            return self._error(404, "NoSuchBucket")
        current = objects.get(params["Key"])
        if params.get("IfNoneMatch") == "*" and current is not None:
            return self._error(412, "PreconditionFailed")
        if "IfMatch" in params:
            if current is None:
                return self._error(404, "NoSuchKey")
            if current.version != params["IfMatch"]:
                return self._error(412, "PreconditionFailed")
        body = params["Body"]
        data = body if isinstance(body, bytes) else body.read()
        etag = f'"{hashlib.md5(data).hexdigest()}"'
        objects[params["Key"]] = StoredObject(
            data=data,
            version=etag,
            content_type=params.get("ContentType", "binary/octet-stream"),
            metadata=dict(params.get("Metadata", {})),
        )
        return 200, {"ETag": etag}

    def _GetObject(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        objects = self._objects(params["Bucket"])
        if objects is None:
            return self._error(404, "NoSuchBucket")
        stored = objects.get(params["Key"])
        if stored is None:
            return self._error(404, "NoSuchKey")
        return 200, {
            "Body": StreamingBody(io.BytesIO(stored.data), len(stored.data)),
            "ContentLength": len(stored.data),
            "ETag": stored.version,
            "ContentType": stored.content_type,
            "Metadata": dict(stored.metadata),
        }

    def _HeadObject(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stored = (self._objects(params["Bucket"]) or {}).get(params["Key"])
        if stored is None:
            # A HEAD response has no body: botocore reports only the status.
            return self._error(404, "404")
        return 200, {
            "ContentLength": len(stored.data),
            "ETag": stored.version,
            "ContentType": stored.content_type,
            "Metadata": dict(stored.metadata),
        }

    def _DeleteObject(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        objects = self._objects(params["Bucket"])
        if objects is None:
            return self._error(404, "NoSuchBucket")
        objects.pop(params["Key"], None)
        return 204, {}

    def _DeleteObjects(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        objects = self._objects(params["Bucket"])
        if objects is None:
            return self._error(404, "NoSuchBucket")
        requested = [item["Key"] for item in params["Delete"]["Objects"]]
        assert len(requested) <= 1000, "S3 accepts at most 1000 keys per DeleteObjects"
        errors = []
        for key in requested:
            if key in self.refuse_delete:
                errors.append({"Key": key, "Code": "AccessDenied", "Message": "Access Denied"})
            else:
                objects.pop(key, None)
        return 200, {"Errors": errors} if errors else {}

    def _ListObjectsV2(self, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        objects = self._objects(params["Bucket"])
        if objects is None:
            return self._error(404, "NoSuchBucket")
        prefix = params.get("Prefix", "")
        keys = sorted((key for key in objects if key.startswith(prefix)), key=lambda key: key.encode("utf-8"))
        # Like S3's opaque tokens, a continuation marks the last key returned,
        # so deleting listed keys does not shift later pages.
        after = params.get("ContinuationToken")
        remaining = [key for key in keys if after is None or key.encode("utf-8") > after.encode("utf-8")]
        page = remaining[: self.page_size]
        parsed: dict[str, Any] = {
            "Contents": [{"Key": key, "Size": len(objects[key].data)} for key in page],
            "KeyCount": len(page),
            "Prefix": prefix,
            "IsTruncated": len(page) < len(remaining),
        }
        if parsed["IsTruncated"]:
            parsed["NextContinuationToken"] = page[-1]
        return 200, parsed
