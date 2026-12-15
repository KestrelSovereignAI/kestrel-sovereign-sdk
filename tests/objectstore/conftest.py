"""Every ObjectStore backend the contract suite runs against.

The in-memory targets always run. The emulator targets run when their
environment variable points at a running emulator, and skip otherwise:

- ``KESTREL_TEST_GCS_EMULATOR_URL``: a fake-gcs-server base URL, for example
  ``http://127.0.0.1:4443``.
- ``KESTREL_TEST_AZURITE_CONNECTION_STRING``: an Azurite blob connection string.

Each emulator test gets a fresh bucket or container, deleted afterwards.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from kestrel_sdk.objectstore import ObjectStore
from kestrel_sdk.objectstore.azure_blob import AzureBlobObjectStore
from kestrel_sdk.objectstore.gcs import GCSObjectStore
from kestrel_sdk.objectstore.s3 import S3ObjectStore
from tests.objectstore.fakes import FakeAzure, FakeGCS, FakeS3, isolate_aws_environment

GCS_EMULATOR_URL = "KESTREL_TEST_GCS_EMULATOR_URL"
AZURITE_CONNECTION_STRING = "KESTREL_TEST_AZURITE_CONNECTION_STRING"


@dataclass(frozen=True)
class StoreTarget:
    name: str
    store: ObjectStore
    serves_http: bool
    """Whether this test process can fetch the target's presigned URLs."""


def _fresh_name() -> str:
    return f"kestrel-os-{uuid.uuid4().hex[:20]}"


def _gcs_fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[StoreTarget]:
    fake = FakeGCS("test-bucket")
    yield StoreTarget("gcs-fake", GCSObjectStore("test-bucket", client=fake.client()), serves_http=False)


def _azure_fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[StoreTarget]:
    fake = FakeAzure("test-container")
    store = AzureBlobObjectStore("test-container", service_client=fake.service_client())
    yield StoreTarget("azure-fake", store, serves_http=False)


def _s3_fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[StoreTarget]:
    isolate_aws_environment(monkeypatch)
    fake = FakeS3.with_buckets("test-bucket", page_size=2)
    yield StoreTarget("s3-fake", S3ObjectStore("test-bucket", client=fake.client()), serves_http=False)


def _gcs_emulator(monkeypatch: pytest.MonkeyPatch) -> Iterator[StoreTarget]:
    url = os.environ.get(GCS_EMULATOR_URL)
    if not url:
        pytest.skip(f"{GCS_EMULATOR_URL} is not set; the GCS emulator suite did not run")
    from google.cloud import storage

    from tests.objectstore.emulators import emulator_signing_credentials

    client = storage.Client(
        project="kestrel-objectstore-test",
        credentials=emulator_signing_credentials(),
        client_options={"api_endpoint": url},
    )
    bucket = client.create_bucket(_fresh_name())
    try:
        yield StoreTarget("gcs-emulator", GCSObjectStore(bucket.name, client=client), serves_http=True)
    finally:
        for blob in client.list_blobs(bucket):
            blob.delete()
        bucket.delete()


def _azurite(monkeypatch: pytest.MonkeyPatch) -> Iterator[StoreTarget]:
    connection_string = os.environ.get(AZURITE_CONNECTION_STRING)
    if not connection_string:
        pytest.skip(f"{AZURITE_CONNECTION_STRING} is not set; the Azurite suite did not run")
    from azure.storage.blob import BlobServiceClient

    service = BlobServiceClient.from_connection_string(connection_string)
    container = service.create_container(_fresh_name())
    try:
        store = AzureBlobObjectStore(container.container_name, service_client=service)
        yield StoreTarget("azurite", store, serves_http=True)
    finally:
        container.delete_container()


_TARGETS = {
    "gcs-fake": _gcs_fake,
    "azure-fake": _azure_fake,
    "s3-fake": _s3_fake,
    "gcs-emulator": _gcs_emulator,
    "azurite": _azurite,
}


@pytest.fixture(params=sorted(_TARGETS))
def target(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[StoreTarget]:
    yield from _TARGETS[request.param](monkeypatch)
