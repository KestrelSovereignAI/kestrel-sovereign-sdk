"""What each backend adds to the contract: extras, buckets and provider mapping."""

from __future__ import annotations

import hashlib
import inspect
import json
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from botocore.exceptions import ClientError
from google.api_core.exceptions import NotFound
from google.cloud import storage

from kestrel_sdk.objectstore import (
    BucketNotConfiguredError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStat,
    ObjectStore,
    ObjectStoreError,
    VersionMismatchError,
)
from kestrel_sdk.objectstore._base import ObjectStoreBase, WriteRequest
from kestrel_sdk.objectstore.azure_blob import AzureBlobObjectStore
from kestrel_sdk.objectstore.gcs import GCSObjectStore
from kestrel_sdk.objectstore.s3 import S3ObjectStore
from tests.objectstore.fakes import (
    FakeAzure,
    FakeBlobClient,
    FakeGCS,
    FakeS3,
    StoredObject,
    _azure_error,
    isolate_aws_environment,
)

BACKENDS: dict[str, dict[str, Any]] = {
    "gcs": {
        "module": "kestrel_sdk.objectstore.gcs",
        "cls": "GCSObjectStore",
        "blocked": ["google.cloud.storage"],
        "library": "google-cloud-storage",
        "kwargs": {},
    },
    "azure": {
        "module": "kestrel_sdk.objectstore.azure_blob",
        "cls": "AzureBlobObjectStore",
        "blocked": ["azure"],
        "library": "azure-storage-blob",
        "kwargs": {"service_client": None},
    },
    "s3": {
        "module": "kestrel_sdk.objectstore.s3",
        "cls": "S3ObjectStore",
        "blocked": ["boto3", "botocore"],
        "library": "boto3",
        "kwargs": {},
    },
}

_WITHOUT_LIBRARY_SCRIPT = r"""
import importlib, importlib.abc, json, sys

blocked = tuple(json.loads(sys.argv[1]))
backend = getattr(importlib.import_module(sys.argv[2]), sys.argv[3])
kwargs = json.loads(sys.argv[4])


class WithoutLibrary(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == root or fullname.startswith(root + ".") for root in blocked):
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return None


sys.meta_path.insert(0, WithoutLibrary())
result = {}
try:
    backend(None, **kwargs)
except Exception as error:
    result["unset_bucket"] = type(error).__name__
try:
    backend("configured-bucket", **kwargs)
except Exception as error:
    result.update(
        type=type(error).__name__,
        message=str(error),
        extra=getattr(error, "extra", None),
        backend=getattr(error, "backend", None),
        is_import_error=isinstance(error, ImportError),
        cause=type(error.__cause__).__name__,
    )
print(json.dumps(result))
"""


@pytest.mark.parametrize("extra", sorted(BACKENDS))
def test_backend_without_its_extra_fails_naming_the_extra(extra: str) -> None:
    backend = BACKENDS[extra]
    completed = subprocess.run(
        [
            sys.executable, "-I", "-c", _WITHOUT_LIBRARY_SCRIPT,
            json.dumps(backend["blocked"]), backend["module"], backend["cls"], json.dumps(backend["kwargs"]),
        ],
        capture_output=True, text=True, timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)

    assert result["type"] == "MissingExtraError"
    assert result["extra"] == extra
    assert result["backend"] == backend["cls"]
    assert f"[{extra}]" in result["message"] and backend["library"] in result["message"]
    assert result["is_import_error"] is True
    assert result["cause"] == "ModuleNotFoundError"
    # The bucket is checked first, so a misconfiguration is named even without the extra.
    assert result["unset_bucket"] == "BucketNotConfiguredError"


StoreFactory = Callable[[object], ObjectStore]

FACTORIES: dict[str, tuple[StoreFactory, str]] = {
    "gcs": (lambda bucket: GCSObjectStore(bucket, client=FakeGCS().client()), "bucket"),
    "azure": (
        lambda bucket: AzureBlobObjectStore(bucket, service_client=FakeAzure().service_client()),
        "container",
    ),
    "s3": (lambda bucket: S3ObjectStore(bucket, client=object()), "bucket"),
}


@pytest.mark.parametrize("backend", sorted(FACTORIES))
@pytest.mark.parametrize("bucket", [None, "", "   "])
def test_unset_bucket_is_refused_by_name(backend: str, bucket: object) -> None:
    factory, noun = FACTORIES[backend]

    with pytest.raises(BucketNotConfiguredError) as raised:
        factory(bucket)

    assert f"no {noun} configured" in str(raised.value)
    assert raised.value.backend in str(raised.value)


@pytest.mark.parametrize("backend", sorted(FACTORIES))
@pytest.mark.parametrize("bucket", ["has space", "has/slash", "back\\slash", "tab\tname"])
def test_malformed_bucket_names_are_refused(backend: str, bucket: str) -> None:
    with pytest.raises(ValueError):
        FACTORIES[backend][0](bucket)


@pytest.mark.parametrize("backend", sorted(FACTORIES))
def test_non_string_bucket_is_refused(backend: str) -> None:
    with pytest.raises(TypeError):
        FACTORIES[backend][0](42)


@pytest.mark.parametrize("cls", [GCSObjectStore, AzureBlobObjectStore, S3ObjectStore])
def test_no_backend_defaults_its_bucket(cls: type) -> None:
    first = next(iter(inspect.signature(cls).parameters.values()))

    assert first.name in ("bucket", "container")
    assert first.default is inspect.Parameter.empty


@pytest.mark.parametrize(
    ("cls", "unique"), [(GCSObjectStore, True), (AzureBlobObjectStore, True), (S3ObjectStore, False)]
)
def test_each_backend_declares_whether_its_versions_are_unique_per_write(cls: type, unique: bool) -> None:
    # Declared in the backend's own class body: the base class has no default.
    assert cls.__dict__["versions_unique_per_write"] is unique
    assert "versions_unique_per_write" not in vars(ObjectStoreBase)


class _ProviderCallRefused(AssertionError):
    pass


class _NoProviderCalls(ObjectStoreBase):
    """A backend whose every provider primitive fails the test if reached."""

    versions_unique_per_write = True

    def _refuse(self, *args: object) -> Any:
        raise _ProviderCallRefused(f"a provider primitive was called with {args!r}")

    def _load(self, key: str) -> bytes:
        return self._refuse(key)

    def _head(self, key: str) -> ObjectStat | None:
        return self._refuse(key)

    def _save(self, write: WriteRequest) -> ObjectStat:
        return self._refuse(write)

    def _save_if_absent(self, write: WriteRequest) -> ObjectStat:
        return self._refuse(write)

    def _write_if_version_matches(self, write: WriteRequest, expected_version: str) -> ObjectStat:
        return self._refuse(write, expected_version)

    def _delete(self, key: str) -> None:
        self._refuse(key)

    def _list_keys(self, prefix: str) -> Any:
        return self._refuse(prefix)

    def _presigned_url(self, key: str, expires_in_seconds: int) -> str:
        return self._refuse(key, expires_in_seconds)

    def _durable_url(self, key: str) -> str:
        return self._refuse(key)


@pytest.mark.parametrize("version", ["*", '"0x1","0x2"', 'W/"0x1"', '"0x1" ', "١٢"])
def test_an_invalid_version_is_refused_before_any_provider_call(version: str) -> None:
    with pytest.raises(ValueError, match="expected_version"):
        _NoProviderCalls().write_if_version_matches("k", b"v", expected_version=version)


def test_a_key_over_the_segment_limit_is_refused_before_any_provider_call() -> None:
    store = _NoProviderCalls()
    key = "/".join(["s"] * 255)

    for call in (
        lambda: store.load(key),
        lambda: store.save(key, b"v"),
        lambda: store.write_if_version_matches(key, b"v", expected_version='"0x1"'),
        lambda: store.presigned_url(key, expires_in=timedelta(minutes=1)),
    ):
        with pytest.raises(ValueError, match="at most 254"):
            call()
    with pytest.raises(_ProviderCallRefused):
        store.load("/".join(["s"] * 254))


def test_unset_bucket_is_refused_before_any_default_client_is_built(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_client(*args: object, **kwargs: object) -> None:
        raise AssertionError("a client was built for an unset bucket")

    monkeypatch.setattr(storage, "Client", no_client)
    monkeypatch.setattr(boto3, "client", no_client)

    with pytest.raises(BucketNotConfiguredError):
        GCSObjectStore(None)
    with pytest.raises(BucketNotConfiguredError):
        S3ObjectStore(None)


# --- GCS -----------------------------------------------------------------------------


@pytest.fixture
def gcs() -> tuple[GCSObjectStore, FakeGCS]:
    fake = FakeGCS("test-bucket")
    return GCSObjectStore("test-bucket", client=fake.client()), fake


def test_gcs_default_client_uses_application_default_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGCS("configured")
    calls = []

    def client(*args: object, **kwargs: object) -> object:
        calls.append((args, kwargs))
        return fake.client()

    monkeypatch.setattr(storage, "Client", client)
    store = GCSObjectStore("configured")

    assert calls == [((), {})]
    assert store.bucket == "configured"
    store.save("k", b"v")
    assert fake.buckets["configured"]["k"].data == b"v"


@pytest.mark.parametrize("version", ["abc", "0", "007", "-1", "1.0", '"0x8D"'])
def test_gcs_refuses_a_version_that_is_not_a_generation_without_writing(
    gcs: tuple[GCSObjectStore, FakeGCS], version: str
) -> None:
    store, fake = gcs
    saved = store.save("k", b"original")

    with pytest.raises(VersionMismatchError):
        store.write_if_version_matches("k", b"changed", expected_version=version)

    assert store.stat("k") == saved
    assert fake.buckets["test-bucket"]["k"].data == b"original"


def test_gcs_version_is_the_generation(gcs: tuple[GCSObjectStore, FakeGCS]) -> None:
    store, fake = gcs

    saved = store.save("k", b"v", content_type="text/csv")

    stored = fake.buckets["test-bucket"]["k"]
    assert saved.version == str(stored.version)
    assert stored.content_type == "text/csv"


def test_gcs_default_content_type_is_octet_stream(gcs: tuple[GCSObjectStore, FakeGCS]) -> None:
    store, fake = gcs

    store.save("k", b"v")

    assert fake.buckets["test-bucket"]["k"].content_type == "application/octet-stream"


def test_gcs_presigned_url_is_a_v4_get(gcs: tuple[GCSObjectStore, FakeGCS]) -> None:
    store, fake = gcs

    store.presigned_url("a/b", expires_in=timedelta(minutes=5))

    assert fake.signed_urls == [
        {"key": "a/b", "version": "v4", "expiration": timedelta(seconds=300), "method": "GET"}
    ]


def test_gcs_durable_url_is_the_public_object_url(gcs: tuple[GCSObjectStore, FakeGCS]) -> None:
    store, _ = gcs

    assert store.durable_url("a b/c?d") == "https://storage.googleapis.com/test-bucket/a%20b/c%3Fd"


def test_gcs_missing_bucket_fails_writes_with_the_provider_error() -> None:
    store = GCSObjectStore("no-such-bucket", client=FakeGCS().client())

    with pytest.raises(NotFound):
        store.save("k", b"v")
    with pytest.raises(NotFound):
        store.save_if_absent("k", b"v")
    # GCS reports a missing bucket on read and delete the same way as a missing object.
    with pytest.raises(ObjectNotFoundError):
        store.load("k")
    assert store.head("k") is None
    store.delete("k")


def test_gcs_object_without_a_generation_is_a_store_error(gcs: tuple[GCSObjectStore, FakeGCS]) -> None:
    store, fake = gcs
    store.save("k", b"v")
    fake.buckets["test-bucket"]["k"].version = None

    with pytest.raises(ObjectStoreError, match="no generation"):
        store.stat("k")


# --- Azure Blob ---------------------------------------------------------------------------


class _TokenCredential:
    def get_token(self, *scopes: str, **kwargs: object) -> object:
        raise AssertionError("signing a user delegation SAS needs no token in this fake")


def _sas(url: str) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}


def test_azure_shared_key_signs_a_read_only_service_sas() -> None:
    fake = FakeAzure("c")
    store = AzureBlobObjectStore("c", service_client=fake.service_client())
    before = datetime.now(timezone.utc)

    url = store.presigned_url("a/b c", expires_in=timedelta(minutes=5))

    query = _sas(url)
    assert url.startswith("https://fakeaccount.blob.core.windows.net/c/a/b%20c?")
    assert query["sp"] == "r" and query["sr"] == "b" and query["sig"]
    assert "skoid" not in query
    expiry = datetime.strptime(query["se"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert timedelta(minutes=4) < expiry - before <= timedelta(minutes=5)
    assert fake.delegation_key_requests == []


def _sas_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def test_azure_token_credential_signs_a_user_delegation_sas() -> None:
    fake = FakeAzure("c")
    store = AzureBlobObjectStore("c", service_client=fake.service_client(_TokenCredential()))
    before = datetime.now(timezone.utc)

    url = store.presigned_url("k", expires_in=timedelta(hours=2))

    query = _sas(url)
    assert query["sp"] == "r" and query["skoid"] and query["sig"]
    [(start, expiry)] = fake.delegation_key_requests
    # The key starts 15 minutes back, for clock skew; the URL still lasts the 2 hours asked.
    assert expiry - start == timedelta(hours=2, minutes=15)
    assert timedelta(hours=1, minutes=59) < expiry - before <= timedelta(hours=2, seconds=1)
    assert _sas_time(query["se"]) == expiry.replace(microsecond=0)


def test_azure_token_signing_at_seven_days_tolerates_a_client_clock_ahead_of_azure() -> None:
    fake = FakeAzure("c", server_clock_behind=timedelta(minutes=10))
    store = AzureBlobObjectStore("c", service_client=fake.service_client(_TokenCredential()))
    before = datetime.now(timezone.utc)

    url = store.presigned_url("k", expires_in=timedelta(days=7))

    [(start, expiry)] = fake.delegation_key_requests
    server_now = fake.server_now()
    assert start <= server_now, "the key must already be valid on Azure's clock"
    assert expiry <= server_now + timedelta(days=7)
    # At the 7-day maximum the URL ends the 15-minute margin early, and says so in its SAS.
    assert expiry - start == timedelta(days=7)
    assert timedelta(0) <= expiry - before - timedelta(days=7, minutes=-15) < timedelta(seconds=1)
    assert _sas_time(_sas(url)["se"]) == expiry.replace(microsecond=0)


def test_azure_token_signing_fails_loudly_past_the_clock_skew_margin() -> None:
    fake = FakeAzure("c", server_clock_behind=timedelta(minutes=20))
    store = AzureBlobObjectStore("c", service_client=fake.service_client(_TokenCredential()))

    with pytest.raises(HttpResponseError) as raised:
        store.presigned_url("k", expires_in=timedelta(days=7))
    assert raised.value.status_code == 400


def test_azure_client_without_a_signing_credential_cannot_presign() -> None:
    fake = FakeAzure("c")
    service = fake.service_client(url_query="sv=2025-01-05&sig=client-secret")
    store = AzureBlobObjectStore("c", service_client=service)

    with pytest.raises(ObjectStoreError, match="cannot sign"):
        store.presigned_url("k", expires_in=timedelta(minutes=1))
    assert store.durable_url("k") == "https://fakeaccount.blob.core.windows.net/c/k"


def test_azure_requires_a_service_client() -> None:
    with pytest.raises(TypeError):
        AzureBlobObjectStore("c", service_client=None)  # type: ignore[arg-type]


def test_azure_version_is_the_etag_and_settings_are_stored() -> None:
    fake = FakeAzure("c")
    store = AzureBlobObjectStore("c", service_client=fake.service_client())

    saved = store.save("k", b"v", metadata={"a": "1"})

    stored = fake.containers["c"]["k"]
    assert saved.version == stored.version
    assert stored.content_type == "application/octet-stream"
    assert stored.metadata == {"a": "1"}
    assert store.container == "c"


def test_azure_missing_container_is_not_a_missing_object() -> None:
    store = AzureBlobObjectStore("absent", service_client=FakeAzure().service_client())

    for call in (
        lambda: store.load("k"),
        lambda: store.load_if_exists("k"),
        lambda: store.head("k"),
        lambda: store.delete("k"),
        lambda: store.save_if_absent("k", b"v"),
        lambda: store.write_if_version_matches("k", b"v", expected_version='"0x1"'),
    ):
        with pytest.raises(ResourceNotFoundError) as raised:
            call()
        assert raised.value.error_code == "ContainerNotFound"


@pytest.mark.parametrize(
    ("error_type", "code"),
    [(ResourceExistsError, "ContainerBeingDeleted"), (ResourceModifiedError, "LeaseIdMissing")],
)
def test_azure_unrelated_conflicts_are_not_reported_as_refusals(
    monkeypatch: pytest.MonkeyPatch, error_type: type[Exception], code: str
) -> None:
    fake = FakeAzure("c")
    store = AzureBlobObjectStore("c", service_client=fake.service_client())
    current = store.save("k", b"v")

    def refuse(self: FakeBlobClient, *args: object, **kwargs: object) -> None:
        raise _azure_error(error_type, code, "unrelated")

    monkeypatch.setattr(FakeBlobClient, "upload_blob", refuse)

    with pytest.raises(error_type):
        store.save_if_absent("new", b"v")
    with pytest.raises(error_type):
        store.write_if_version_matches("k", b"w", expected_version=current.version)


# --- S3 ---------------------------------------------------------------------------------------


@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch) -> tuple[S3ObjectStore, FakeS3]:
    isolate_aws_environment(monkeypatch)
    fake = FakeS3.with_buckets("test-bucket")
    return S3ObjectStore("test-bucket", client=fake.client()), fake


def _puts(fake: FakeS3) -> list[dict[str, Any]]:
    return [params for operation, params in fake.calls if operation == "PutObject"]


def test_s3_default_client_uses_boto3_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: calls.append((args, kwargs)) or object())

    store = S3ObjectStore("configured")

    [(args, kwargs)] = calls
    assert args == ("s3",) and set(kwargs) == {"config"}
    assert kwargs["config"].signature_version == "s3v4"
    assert store.bucket == "configured"


def test_s3_refuses_to_presign_with_signature_version_2(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_aws_environment(monkeypatch)
    fake = FakeS3.with_buckets("test-bucket")
    store = S3ObjectStore("test-bucket", client=fake.client(signature_version=None))

    with pytest.raises(ObjectStoreError, match="signature_version='s3v4'"):
        store.presigned_url("k", expires_in=timedelta(minutes=5))


def test_s3_sends_conditional_headers_only_on_conditional_writes(s3: tuple[S3ObjectStore, FakeS3]) -> None:
    store, fake = s3

    first = store.save_if_absent("k", b"one", metadata={"a": "1"})
    second = store.write_if_version_matches("k", b"two", expected_version=first.version)
    store.save("k", b"three", content_type="text/plain")

    created, updated, saved = _puts(fake)
    assert created["IfNoneMatch"] == "*" and "IfMatch" not in created
    assert updated["IfMatch"] == first.version and "IfNoneMatch" not in updated
    assert "IfMatch" not in saved and "IfNoneMatch" not in saved
    assert created["ContentType"] == "application/octet-stream" and saved["ContentType"] == "text/plain"
    assert created["Metadata"] == {"a": "1"}
    assert second.version == f'"{hashlib.md5(b"two").hexdigest()}"'


def test_s3_identical_bytes_keep_the_version(s3: tuple[S3ObjectStore, FakeS3]) -> None:
    store, _ = s3

    assert store.save("k", b"same").version == store.save("k", b"same").version


@pytest.mark.parametrize(
    ("write", "refusal"),
    [("save_if_absent", ObjectAlreadyExistsError), ("write_if_version_matches", VersionMismatchError)],
)
def test_s3_concurrent_conditional_write_conflict_is_a_refusal(
    s3: tuple[S3ObjectStore, FakeS3], write: str, refusal: type[Exception]
) -> None:
    store, fake = s3
    current = store.save("k", b"v")
    fake.fail_next["PutObject"] = (409, "ConditionalRequestConflict")
    kwargs = {"expected_version": current.version} if write == "write_if_version_matches" else {}

    with pytest.raises(refusal):
        getattr(store, write)("k" if kwargs else "new", b"w", **kwargs)


def test_s3_unrelated_errors_on_conditional_writes_propagate(s3: tuple[S3ObjectStore, FakeS3]) -> None:
    store, fake = s3
    current = store.save("k", b"v")

    fake.fail_next["PutObject"] = (403, "AccessDenied")
    with pytest.raises(ClientError) as raised:
        store.write_if_version_matches("k", b"w", expected_version=current.version)
    assert not isinstance(raised.value, ObjectStoreError)

    fake.fail_next["PutObject"] = (403, "AccessDenied")
    with pytest.raises(ClientError):
        store.save_if_absent("new", b"w")


def test_s3_missing_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_aws_environment(monkeypatch)
    store = S3ObjectStore("no-such-bucket", client=FakeS3.with_buckets().client())

    for call in (lambda: store.load("k"), lambda: store.save("k", b"v"), lambda: store.delete_prefix("p/")):
        with pytest.raises(ClientError) as raised:
            call()
        assert raised.value.response["Error"]["Code"] == "NoSuchBucket"
    # A HEAD response has no body, so S3 reports a missing bucket like a missing object.
    assert store.head("k") is None


def test_s3_delete_prefix_deletes_in_batches_of_one_thousand(s3: tuple[S3ObjectStore, FakeS3]) -> None:
    store, fake = s3
    objects = fake.buckets["test-bucket"]
    for key in [f"bulk/{index:04d}" for index in range(2500)] + ["bulkhead"]:
        objects[key] = StoredObject(data=b"", version='"e"', content_type="x/y", metadata={})

    assert store.delete_prefix("bulk/") == 2500

    batches = [len(params["Delete"]["Objects"]) for operation, params in fake.calls if operation == "DeleteObjects"]
    assert batches == [1000, 1000, 500]
    assert list(objects) == ["bulkhead"]


def test_s3_delete_prefix_reports_keys_s3_did_not_delete(s3: tuple[S3ObjectStore, FakeS3]) -> None:
    store, fake = s3
    for key in ("p/a", "p/b", "p/c"):
        store.save(key, b"x")
    fake.refuse_delete = {"p/b"}

    with pytest.raises(ObjectStoreError, match="did not delete 1 of 3 .*'AccessDenied'"):
        store.delete_prefix("p/")


def test_s3_presigned_url_is_signed_by_botocore(s3: tuple[S3ObjectStore, FakeS3]) -> None:
    store, _ = s3

    url = store.presigned_url("a b/c", expires_in=timedelta(minutes=5))

    query = _sas(url)
    assert query["X-Amz-Expires"] == "300"
    assert query["X-Amz-Credential"].startswith("AKIAFAKEFAKEFAKEFAKE/")
    assert query["X-Amz-Signature"]


def test_s3_durable_url_is_path_style_on_the_client_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_aws_environment(monkeypatch)
    fake = FakeS3.with_buckets("test-bucket")
    custom = S3ObjectStore("test-bucket", client=fake.client(endpoint_url="http://127.0.0.1:9000/"))
    default = S3ObjectStore("test-bucket", client=fake.client())

    assert custom.durable_url("a b/c?d") == "http://127.0.0.1:9000/test-bucket/a%20b/c%3Fd"
    assert default.durable_url("k").endswith(".amazonaws.com/test-bucket/k")
