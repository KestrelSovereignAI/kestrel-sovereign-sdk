"""The provider-neutral ObjectStore protocol."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import ClassVar, Protocol, runtime_checkable

from .models import ObjectStat


@runtime_checkable
class ObjectStore(Protocol):
    """Bytes addressed by key in one bucket (an Azure container).

    Keys are 1 to 1024 UTF-8 bytes of at most 254 ``/``-separated segments:
    no leading ``/``, no trailing ``.``, no empty, ``.`` or ``..`` segment, and
    no control character or backslash. (254 is the segment limit of an Azure
    account without a hierarchical namespace; it applies on every backend.)
    Metadata
    names match ``[a-z][a-z0-9_]*`` and values are non-empty printable ASCII;
    names and values total at most 2048 bytes. An ``expected_version`` names
    one version as a backend reported it: a wildcard ``*``, a ``,``-separated
    list or a weak ``W/`` tag is refused. Invalid arguments raise
    ``TypeError`` or ``ValueError`` before any provider call.

    Every write replaces the object's bytes, content type and metadata
    together; nothing is merged. ``content_type`` defaults to
    ``application/octet-stream``. A write returns the :class:`ObjectStat` of
    the object it stored.

    Conditional writes refuse by name: ``save_if_absent`` raises
    ``ObjectAlreadyExistsError`` and ``write_if_version_matches`` raises
    ``VersionMismatchError`` (both are ``ConditionalWriteRefusedError``). A
    refusal reports the backend's answer to the final attempt. If the provider
    client retried after losing the response to an earlier attempt, that
    attempt may have stored this call's bytes; re-read when it matters.

    To update from current content, call ``stat``, then ``load``, then
    ``write_if_version_matches`` with the stat's version. Where
    ``versions_unique_per_write`` is true, any write after the ``stat`` makes
    the conditional write refuse. Where it is false (S3), a write after the
    ``stat`` that changes the bytes makes it refuse only while the bytes stay
    changed: a later write that restores the bytes the ``stat`` saw restores
    its version, and the conditional write succeeds over both writes.

    Only the named errors in ``kestrel_sdk.objectstore.errors`` are contract
    outcomes. Other provider failures (authentication, network, throttling, a
    missing bucket on write) propagate unchanged from the provider's client
    library. The outcome of a write that fails that way is unknown: read it
    back, never assume either way. Some providers cannot tell a missing
    bucket from a missing object: GCS on every read and on ``delete``, S3 on
    ``head`` and ``stat``.

    Methods block. Async callers run them in a worker thread, for example with
    ``asyncio.to_thread``.
    """

    versions_unique_per_write: ClassVar[bool]
    """Whether every write gives the object a version no earlier write to its key had.

    True on GCS, where each write makes a new generation, and on Azure, where
    each write makes a new ETag: a conditional write then refuses after any
    intervening write, even one that stored earlier bytes again. False on S3,
    whose version is the ETag, derived from the bytes for most objects: bytes
    the object held before bring back the version they had, so a conditional
    write made with that version succeeds over the writes in between (an ABA).

    False means the backend does not promise it. A caller that must detect
    every intervening write on such a backend never stores the same bytes at
    the key twice, deletes included: for example a random value chosen each
    time it creates the object, with a counter each later write increments.
    A counter alone starts over when the object is deleted and created again.
    """

    def load(self, key: str) -> bytes:
        """Return the object's bytes, or raise ``ObjectNotFoundError``."""
        ...

    def load_if_exists(self, key: str) -> bytes | None:
        """Return the object's bytes, or ``None`` if no object is stored."""
        ...

    def save(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectStat:
        """Store ``data`` at ``key``, replacing any object stored there."""
        ...

    def save_if_absent(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectStat:
        """Store ``data`` only if no object is stored at ``key``.

        Raises ``ObjectAlreadyExistsError`` and stores nothing otherwise.
        """
        ...

    def write_if_version_matches(
        self,
        key: str,
        data: bytes,
        *,
        expected_version: str,
        content_type: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectStat:
        """Store ``data`` only if the stored object is at ``expected_version``.

        Raises ``VersionMismatchError`` and stores nothing if the stored
        version differs or no object is stored. Pass the returned stat's
        version to the next conditional write.
        """
        ...

    def delete(self, key: str) -> None:
        """Remove the object. Deleting a key with no object is not an error."""
        ...

    def delete_prefix(self, prefix: str) -> int:
        """Remove every object whose key starts with ``prefix``.

        Returns how many objects the listing found; each is absent when the
        call returns. Objects written under the prefix during the call may
        remain. An empty prefix is refused, because it would name the whole
        bucket.
        """
        ...

    def presigned_url(self, key: str, *, expires_in: timedelta) -> str:
        """Return a URL that grants a plain HTTP GET of the object.

        ``expires_in`` is whole seconds from 1 second to 7 days. The URL
        carries a credential: treat it as a secret. Signing does not check
        that the object exists. Azure, signing with a token credential, ends
        a URL at most 7 days less 15 minutes after signing, to tolerate a
        client clock ahead of Azure's.
        """
        ...

    def durable_url(self, key: str) -> str:
        """Return the object's stable HTTP(S) URL.

        It carries no credential and does not expire. It serves the object
        only if the bucket's access policy permits anonymous reads, which this
        contract never changes.
        """
        ...

    def head(self, key: str) -> ObjectStat | None:
        """Return the object's stat, or ``None`` if no object is stored."""
        ...

    def stat(self, key: str) -> ObjectStat:
        """Return the object's stat, or raise ``ObjectNotFoundError``."""
        ...
