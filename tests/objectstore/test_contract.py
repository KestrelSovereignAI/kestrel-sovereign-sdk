"""The one ObjectStore contract suite, run against every backend target."""

from __future__ import annotations

import urllib.request
import uuid
from datetime import timedelta
from urllib.parse import unquote, urlsplit

import pytest

from kestrel_sdk.objectstore import (
    ConditionalWriteRefusedError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStat,
    ObjectStore,
    VersionMismatchError,
)
from tests.objectstore.conftest import StoreTarget

ODD_KEYS = [
    "plain.txt",
    "nested/dir/object.bin",
    "spaces and ünïcødé ✓/file name.txt",
    "query?and#fragment%25/50%off.json",
    "a/.hidden",
    "tilde~/plus+sign=equals&amp",
]


def _fetch(url: str) -> tuple[bytes, str]:
    with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 - local emulator URL
        return response.read(), response.headers.get("Content-Type", "")


def test_every_backend_is_an_object_store(target: StoreTarget) -> None:
    assert isinstance(target.store, ObjectStore)


# --- save / load / head / stat ----------------------------------------------


@pytest.mark.parametrize("key", ODD_KEYS)
def test_save_then_load_round_trips_bytes_and_stat(target: StoreTarget, key: str) -> None:
    store = target.store
    saved = store.save(key, b"payload \x00\xff", content_type="text/plain", metadata={"owner": "kite"})

    assert isinstance(saved, ObjectStat)
    assert isinstance(saved.version, str) and saved.version
    assert saved.size == len(b"payload \x00\xff")
    assert dict(saved.metadata) == {"owner": "kite"}
    assert store.load(key) == b"payload \x00\xff"
    assert store.stat(key) == saved
    assert store.head(key) == saved


def test_empty_object_round_trips(target: StoreTarget) -> None:
    saved = target.store.save("empty", b"")

    assert saved.size == 0
    assert dict(saved.metadata) == {}
    assert target.store.load("empty") == b""
    assert target.store.stat("empty") == saved


def test_missing_object_reads(target: StoreTarget) -> None:
    store = target.store

    with pytest.raises(ObjectNotFoundError) as raised:
        store.load("missing/object")
    assert raised.value.key == "missing/object"
    with pytest.raises(ObjectNotFoundError):
        store.stat("missing/object")
    assert store.load_if_exists("missing/object") is None
    assert store.head("missing/object") is None


def test_load_if_exists_returns_stored_bytes(target: StoreTarget) -> None:
    target.store.save("present", b"here")

    assert target.store.load_if_exists("present") == b"here"


def test_save_replaces_bytes_and_metadata_without_merging(target: StoreTarget) -> None:
    store = target.store
    first = store.save("doc", b"first", metadata={"a": "1", "b": "2"})
    second = store.save("doc", b"second version", metadata={"c": "3"})

    assert second.version != first.version
    assert second.size == len(b"second version")
    assert dict(second.metadata) == {"c": "3"}
    assert store.load("doc") == b"second version"
    assert store.stat("doc") == second


# --- conditional writes -----------------------------------------------------------


def test_save_if_absent_creates(target: StoreTarget) -> None:
    created = target.store.save_if_absent("lock", b"holder=a", metadata={"holder": "a"})

    assert created.size == len(b"holder=a")
    assert target.store.stat("lock") == created
    assert target.store.load("lock") == b"holder=a"


def test_save_if_absent_refuses_an_existing_object(target: StoreTarget) -> None:
    store = target.store
    existing = store.save("lock", b"holder=a")

    with pytest.raises(ObjectAlreadyExistsError) as raised:
        store.save_if_absent("lock", b"holder=b")

    assert isinstance(raised.value, ConditionalWriteRefusedError)
    assert raised.value.key == "lock"
    assert store.load("lock") == b"holder=a"
    assert store.stat("lock") == existing


def test_write_if_version_matches_writes_at_the_current_version(target: StoreTarget) -> None:
    store = target.store
    current = store.save("lease", b"epoch=1", metadata={"epoch": "1"})

    written = store.write_if_version_matches(
        "lease", b"epoch=2", expected_version=current.version, metadata={"epoch": "2"}
    )

    assert written.version != current.version
    assert dict(written.metadata) == {"epoch": "2"}
    assert store.load("lease") == b"epoch=2"
    assert store.stat("lease") == written


def test_write_if_version_matches_refuses_a_stale_version(target: StoreTarget) -> None:
    store = target.store
    stale = store.save("lease", b"epoch=1")
    current = store.save("lease", b"epoch=2 by another writer")

    with pytest.raises(VersionMismatchError) as raised:
        store.write_if_version_matches("lease", b"epoch=2 by me", expected_version=stale.version)

    assert isinstance(raised.value, ConditionalWriteRefusedError)
    assert raised.value.key == "lease"
    assert raised.value.expected_version == stale.version
    assert store.load("lease") == b"epoch=2 by another writer"
    assert store.stat("lease") == current


def test_write_if_version_matches_refuses_when_no_object_is_stored(target: StoreTarget) -> None:
    store = target.store
    gone = store.save("lease", b"epoch=1")
    store.delete("lease")

    with pytest.raises(VersionMismatchError):
        store.write_if_version_matches("lease", b"epoch=2", expected_version=gone.version)

    assert store.head("lease") is None


def test_write_if_version_matches_refuses_a_version_from_another_key(target: StoreTarget) -> None:
    store = target.store
    other = store.save("other", b"other bytes")
    store.save("lease", b"lease bytes")

    with pytest.raises(VersionMismatchError):
        store.write_if_version_matches("lease", b"new", expected_version=other.version)


def test_conditional_writes_chain_through_returned_versions(target: StoreTarget) -> None:
    store = target.store
    stat = store.save_if_absent("lease", b"renewal=0")
    for renewal in range(1, 4):
        stat = store.write_if_version_matches("lease", f"renewal={renewal}".encode(), expected_version=stat.version)

    assert store.load("lease") == b"renewal=3"
    assert store.stat("lease") == stat


def test_only_one_of_two_writers_at_the_same_version_succeeds(target: StoreTarget) -> None:
    store = target.store
    seen = store.save("lease", b"free")
    store.write_if_version_matches("lease", b"holder=a", expected_version=seen.version)

    with pytest.raises(VersionMismatchError):
        store.write_if_version_matches("lease", b"holder=b", expected_version=seen.version)
    assert store.load("lease") == b"holder=a"


def test_read_modify_write_refuses_after_an_intervening_write(target: StoreTarget) -> None:
    store = target.store
    store.save("counter", b"1")
    observed = store.stat("counter")
    store.save("counter", b"2")
    value = int(store.load("counter"))

    with pytest.raises(VersionMismatchError):
        store.write_if_version_matches("counter", str(value + 1).encode(), expected_version=observed.version)


def test_read_modify_write_across_a_write_that_restores_the_observed_bytes(target: StoreTarget) -> None:
    """sdk#145's sequence: two writes land between the stat and the conditional write.

    Refused where versions are unique per write. Where they are not (S3), the
    second write restores the version the stat saw and the update succeeds:
    the narrowed guarantee ``versions_unique_per_write`` declares.
    """
    store = target.store
    unique = type(store).versions_unique_per_write
    assert type(unique) is bool
    store.save("counter", b"1")

    observed = store.stat("counter")  # 1. The caller's stat sees the version of "1".
    store.save("counter", b"2")  # 2. B writes "2".
    value = int(store.load("counter"))  # 3. The caller's load returns "2".
    store.save("counter", b"1")  # 4. C writes "1".
    update = str(value + 1).encode()

    if unique:
        with pytest.raises(VersionMismatchError):  # 5. The conditional write refuses.
            store.write_if_version_matches("counter", update, expected_version=observed.version)
        assert store.load("counter") == b"1"
    else:
        # 5. The update computed from B's "2" silently replaces C's "1".
        written = store.write_if_version_matches("counter", update, expected_version=observed.version)
        assert store.load("counter") == b"3"
        assert store.stat("counter") == written


def test_a_conditional_write_across_a_delete_and_create_of_the_same_bytes(target: StoreTarget) -> None:
    """A stalled lock holder's renewal after the lock was released and taken with the same bytes.

    Refused where versions are unique per write. Where they are not (S3), the
    new holder's bytes bring back the stalled holder's version and both hold
    the lock: why a counter alone does not make bytes unique.
    """
    store = target.store
    stalled = store.save_if_absent("locks/prod", b"holder=a;renewal=0")
    store.delete("locks/prod")
    taken = store.save_if_absent("locks/prod", b"holder=a;renewal=0")

    if type(store).versions_unique_per_write:
        with pytest.raises(VersionMismatchError):
            store.write_if_version_matches("locks/prod", b"holder=a;renewal=1", expected_version=stalled.version)
        assert store.stat("locks/prod") == taken
    else:
        assert taken.version == stalled.version
        store.write_if_version_matches("locks/prod", b"holder=a;renewal=1", expected_version=stalled.version)
        assert store.load("locks/prod") == b"holder=a;renewal=1"


def test_bytes_never_repeated_at_the_key_make_every_backend_refuse_after_a_delete(target: StoreTarget) -> None:
    """The remedy ``versions_unique_per_write`` names: a random value per creation, then a counter."""
    store = target.store
    stalled = store.save_if_absent("locks/prod", f"lease={uuid.uuid4()};renewal=0".encode())
    store.delete("locks/prod")
    taken = store.save_if_absent("locks/prod", f"lease={uuid.uuid4()};renewal=0".encode())

    with pytest.raises(VersionMismatchError):
        store.write_if_version_matches("locks/prod", b"lease=stalled;renewal=1", expected_version=stalled.version)
    assert store.stat("locks/prod") == taken


def test_bytes_unique_per_write_make_every_backend_refuse_that_sequence(target: StoreTarget) -> None:
    """Without a delete in between, a counter each write increments is enough."""
    store = target.store
    store.save("counter", b"write=1 value=1")

    observed = store.stat("counter")
    store.save("counter", b"write=2 value=2")
    value = store.load("counter")
    store.save("counter", b"write=3 value=1")

    with pytest.raises(VersionMismatchError):
        store.write_if_version_matches("counter", b"write=4 value=3", expected_version=observed.version)
    assert value == b"write=2 value=2"
    assert store.load("counter") == b"write=3 value=1"


# --- delete -------------------------------------------------------------------------


def test_delete_removes_the_object(target: StoreTarget) -> None:
    target.store.save("doomed", b"bytes")

    target.store.delete("doomed")

    assert target.store.head("doomed") is None
    assert target.store.load_if_exists("doomed") is None


def test_delete_of_a_missing_object_is_not_an_error(target: StoreTarget) -> None:
    target.store.delete("never/stored")

    assert target.store.head("never/stored") is None


def test_delete_prefix_removes_only_keys_under_the_prefix(target: StoreTarget) -> None:
    store = target.store
    for key in ("runs/1/a", "runs/1/b", "runs/1/deep/c", "runs/10/d", "runs/2/e", "other"):
        store.save(key, key.encode())

    assert store.delete_prefix("runs/1/") == 3

    assert [store.head(key) is None for key in ("runs/1/a", "runs/1/b", "runs/1/deep/c")] == [True] * 3
    assert store.load("runs/10/d") == b"runs/10/d"
    assert store.load("runs/2/e") == b"runs/2/e"
    assert store.load("other") == b"other"


def test_delete_prefix_matches_partial_segments(target: StoreTarget) -> None:
    store = target.store
    for key in ("runs/1/a", "runs/10/d", "runs/2/e"):
        store.save(key, b"x")

    assert store.delete_prefix("runs/1") == 2

    assert store.head("runs/2/e") is not None


def test_delete_prefix_with_nothing_under_it_returns_zero(target: StoreTarget) -> None:
    target.store.save("kept", b"x")

    assert target.store.delete_prefix("absent/") == 0
    assert target.store.head("kept") is not None


def test_delete_prefix_spans_listing_pages(target: StoreTarget) -> None:
    store = target.store
    keys = [f"many/{index:02d}" for index in range(7)]
    for key in keys:
        store.save(key, b"x")

    assert store.delete_prefix("many/") == len(keys)
    assert all(store.head(key) is None for key in keys)


@pytest.mark.parametrize("prefix", ["", "/abs", "a//b", "a/../b", "back\\slash", "ctl\x01"])
def test_delete_prefix_refuses_invalid_prefixes(target: StoreTarget, prefix: str) -> None:
    target.store.save("kept", b"x")

    with pytest.raises(ValueError):
        target.store.delete_prefix(prefix)

    assert target.store.head("kept") is not None


# --- URLs -------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ODD_KEYS)
def test_presigned_url_grants_a_plain_get(target: StoreTarget, key: str) -> None:
    store = target.store
    store.save(key, b"signed bytes", content_type="image/png")

    url = store.presigned_url(key, expires_in=timedelta(minutes=5))

    parts = urlsplit(url)
    assert parts.scheme in ("http", "https")
    assert parts.query, "a presigned URL carries its credential in the query"
    assert unquote(parts.path).endswith("/" + key)
    if target.serves_http:
        assert _fetch(url) == (b"signed bytes", "image/png")


def test_presigned_url_does_not_require_the_object(target: StoreTarget) -> None:
    url = target.store.presigned_url("not/yet/stored", expires_in=timedelta(seconds=1))

    assert unquote(urlsplit(url).path).endswith("/not/yet/stored")


@pytest.mark.parametrize(
    "expires_in",
    [timedelta(0), timedelta(seconds=-1), timedelta(days=7, seconds=1), timedelta(seconds=1.5), 60],
)
def test_presigned_url_refuses_lifetimes_outside_one_second_to_seven_days(
    target: StoreTarget, expires_in: object
) -> None:
    with pytest.raises((TypeError, ValueError)):
        target.store.presigned_url("key", expires_in=expires_in)  # type: ignore[arg-type]


def test_presigned_url_accepts_the_seven_day_maximum(target: StoreTarget) -> None:
    url = target.store.presigned_url("key", expires_in=timedelta(days=7))

    assert urlsplit(url).query


@pytest.mark.parametrize("key", ODD_KEYS)
def test_durable_url_is_stable_and_credential_free(target: StoreTarget, key: str) -> None:
    url = target.store.durable_url(key)

    parts = urlsplit(url)
    assert parts.scheme in ("http", "https")
    assert parts.netloc
    assert parts.query == "" and parts.fragment == ""
    assert unquote(parts.path).endswith("/" + key)
    assert target.store.durable_url(key) == url


# --- argument validation ------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/leading",
        "double//slash",
        "trailing/",
        "dot/./segment",
        "dotdot/../segment",
        "..",
        "ends.with.dot.",
        "back\\slash",
        "new\nline",
        "nul\x00byte",
        "del\x7f",
        "lone\ud800surrogate",
        "x" * 1025,
        "é" * 513,
        "/".join(["s"] * 255),
    ],
)
def test_every_operation_refuses_invalid_keys(target: StoreTarget, key: str) -> None:
    store = target.store
    calls = [
        lambda: store.load(key),
        lambda: store.load_if_exists(key),
        lambda: store.save(key, b"x"),
        lambda: store.save_if_absent(key, b"x"),
        lambda: store.write_if_version_matches(key, b"x", expected_version="v"),
        lambda: store.delete(key),
        lambda: store.presigned_url(key, expires_in=timedelta(minutes=1)),
        lambda: store.durable_url(key),
        lambda: store.head(key),
        lambda: store.stat(key),
    ]
    for call in calls:
        with pytest.raises(ValueError):
            call()


def test_keys_at_the_size_limit_are_accepted(target: StoreTarget) -> None:
    # Short segments: fake-gcs-server stores each segment as a file name.
    key = "/".join(["x" * 200] * 5) + "/" + "y" * 19
    assert len(key.encode("utf-8")) == 1024

    target.store.save(key, b"limit")

    assert target.store.load(key) == b"limit"


def test_keys_at_the_segment_limit_are_accepted(target: StoreTarget) -> None:
    key = "/".join(["s"] * 254)

    saved = target.store.save(key, b"deep")

    assert target.store.load(key) == b"deep"
    assert target.store.stat(key) == saved


@pytest.mark.parametrize("key", [None, 7, b"bytes"])
def test_non_string_keys_are_refused(target: StoreTarget, key: object) -> None:
    with pytest.raises(TypeError):
        target.store.load(key)  # type: ignore[arg-type]


@pytest.mark.parametrize("data", ["text", bytearray(b"x"), memoryview(b"x"), None])
def test_writes_refuse_data_that_is_not_bytes(target: StoreTarget, data: object) -> None:
    store = target.store
    for write in (store.save, store.save_if_absent):
        with pytest.raises(TypeError):
            write("key", data)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        store.write_if_version_matches("key", data, expected_version="v")  # type: ignore[arg-type]
    assert store.head("key") is None


@pytest.mark.parametrize(
    "metadata",
    [
        {"Upper": "x"},
        {"has-hyphen": "x"},
        {"1digit": "x"},
        {"": "x"},
        {"empty": ""},
        {"padded": " x"},
        {"non_ascii": "café"},
        {"newline": "a\nb"},
        {"big": "x" * 2046},
    ],
)
def test_writes_refuse_metadata_outside_the_neutral_form(target: StoreTarget, metadata: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        target.store.save("key", b"x", metadata=metadata)
    assert target.store.head("key") is None


def test_metadata_at_the_size_limit_round_trips(target: StoreTarget) -> None:
    metadata = {"a": "x" * 1023, "b": "y" * 1023}

    saved = target.store.save("key", b"x", metadata=metadata)

    assert dict(saved.metadata) == metadata
    assert dict(target.store.stat("key").metadata) == metadata


@pytest.mark.parametrize("content_type", ["", "noslash", "text/plain\r\nX-Injected: 1", "ünï/code"])
def test_writes_refuse_malformed_content_types(target: StoreTarget, content_type: str) -> None:
    with pytest.raises(ValueError):
        target.store.save("key", b"x", content_type=content_type)


@pytest.mark.parametrize("version", ["", None, 5])
def test_write_if_version_matches_refuses_malformed_versions(target: StoreTarget, version: object) -> None:
    target.store.save("key", b"x")

    with pytest.raises((TypeError, ValueError)):
        target.store.write_if_version_matches("key", b"y", expected_version=version)  # type: ignore[arg-type]
    assert target.store.load("key") == b"x"


@pytest.mark.parametrize(
    "template",
    [
        "*",
        "{v},{v}",
        '{v}, "0x0"',
        '"0x0", {v}',
        "W/{v}",
        " {v}",
        "{v} ",
        "{v}\t",
        "{v}\r\nX-Injected: 1",
        '""',
        '"',
        '"a"b"',
        "١٢",
    ],
)
def test_write_if_version_matches_refuses_anything_but_one_opaque_version(
    target: StoreTarget, template: str
) -> None:
    """A wildcard, a list or a weak tag would match versions other than the one named.

    Built around the stored version, so a backend that sent it as a condition
    would match the stored object and overwrite it.
    """
    store = target.store
    current = store.save("key", b"x")
    version = template.format(v=current.version)

    with pytest.raises(ValueError, match="expected_version"):
        store.write_if_version_matches("key", b"y", expected_version=version)

    assert store.load("key") == b"x"
    assert store.stat("key") == current
