"""ObjectStat, the named errors and the package's public surface."""

from __future__ import annotations

import dataclasses

import pytest

import kestrel_sdk.objectstore as objectstore
from kestrel_sdk.objectstore import (
    BucketNotConfiguredError,
    ConditionalWriteRefusedError,
    MissingExtraError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStat,
    ObjectStore,
    ObjectStoreError,
    VersionMismatchError,
)


def test_public_surface() -> None:
    assert set(objectstore.__all__) == {
        "BucketNotConfiguredError",
        "ConditionalWriteRefusedError",
        "MissingExtraError",
        "ObjectAlreadyExistsError",
        "ObjectNotFoundError",
        "ObjectStat",
        "ObjectStore",
        "ObjectStoreError",
        "VersionMismatchError",
    }


def test_object_stat_is_immutable_and_owns_its_metadata() -> None:
    source = {"owner": "kite"}
    stat = ObjectStat(version="v1", size=3, metadata=source)
    source["owner"] = "changed"

    assert stat.metadata == {"owner": "kite"}
    with pytest.raises(TypeError):
        stat.metadata["owner"] = "x"  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        stat.version = "v2"  # type: ignore[misc]


def test_object_stat_compares_and_hashes_by_value() -> None:
    first = ObjectStat(version="v1", size=3, metadata={"a": "1", "b": "2"})
    same = ObjectStat(version="v1", size=3, metadata={"b": "2", "a": "1"})
    other_version = ObjectStat(version="v2", size=3, metadata={"a": "1", "b": "2"})

    assert first == same and hash(first) == hash(same)
    assert first != other_version
    assert len({first, same, other_version}) == 2


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"version": "", "size": 0, "metadata": {}}, ValueError),
        ({"version": 1, "size": 0, "metadata": {}}, TypeError),
        ({"version": None, "size": 0, "metadata": {}}, TypeError),
        ({"version": "v", "size": -1, "metadata": {}}, ValueError),
        ({"version": "v", "size": True, "metadata": {}}, TypeError),
        ({"version": "v", "size": 1.0, "metadata": {}}, TypeError),
        ({"version": "v", "size": 0, "metadata": None}, TypeError),
        ({"version": "v", "size": 0, "metadata": {"a": 1}}, TypeError),
        ({"version": "v", "size": 0, "metadata": {1: "a"}}, TypeError),
    ],
)
def test_object_stat_refuses_malformed_fields(fields: dict, error: type[Exception]) -> None:
    with pytest.raises(error):
        ObjectStat(**fields)


def test_object_stat_accepts_metadata_written_by_other_tools() -> None:
    """Reads report what the provider stores; only writes use the neutral metadata form."""
    stat = ObjectStat(version="v", size=0, metadata={"Content-Hash": "x y", "empty": ""})

    assert stat.metadata["Content-Hash"] == "x y"


def test_error_hierarchy() -> None:
    assert issubclass(ObjectNotFoundError, ObjectStoreError)
    assert issubclass(ObjectAlreadyExistsError, ConditionalWriteRefusedError)
    assert issubclass(VersionMismatchError, ConditionalWriteRefusedError)
    assert issubclass(ConditionalWriteRefusedError, ObjectStoreError)
    assert issubclass(BucketNotConfiguredError, ObjectStoreError)
    assert issubclass(MissingExtraError, ObjectStoreError)
    assert issubclass(MissingExtraError, ImportError)


def test_errors_carry_their_facts() -> None:
    mismatch = VersionMismatchError("lease", '"0x1"')
    missing_extra = MissingExtraError(
        backend="S3ObjectStore", extra="s3", library="boto3", missing_module="botocore"
    )
    bucket = BucketNotConfiguredError("AzureBlobObjectStore", "container")

    assert (mismatch.key, mismatch.expected_version) == ("lease", '"0x1"')
    assert ObjectNotFoundError("k").key == "k"
    assert ObjectAlreadyExistsError("k").key == "k"
    assert (missing_extra.backend, missing_extra.extra, missing_extra.library) == ("S3ObjectStore", "s3", "boto3")
    assert str(missing_extra) == "S3ObjectStore needs the [s3] extra, which installs boto3; module 'botocore' was not found"
    assert str(bucket) == "AzureBlobObjectStore has no container configured; no backend defaults to a named container"
    assert bucket.backend == "AzureBlobObjectStore"


def test_an_object_store_declares_whether_its_versions_are_unique_per_write() -> None:
    """The declaration is part of the protocol: a caller checks it rather than infer it."""
    methods = {
        name: lambda *args, **kwargs: None
        for name in (
            "load", "load_if_exists", "save", "save_if_absent", "write_if_version_matches", "delete",
            "delete_prefix", "presigned_url", "durable_url", "head", "stat",
        )
    }
    undeclared = type("Undeclared", (), methods)
    declared = type("Declared", (), {**methods, "versions_unique_per_write": False})

    assert not isinstance(undeclared(), ObjectStore)
    assert isinstance(declared(), ObjectStore)
