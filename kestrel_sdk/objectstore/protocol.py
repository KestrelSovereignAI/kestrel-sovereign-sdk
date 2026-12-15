"""The provider-neutral ObjectStore protocol."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Protocol, runtime_checkable

from .models import ObjectStat


@runtime_checkable
class ObjectStore(Protocol):
    """Bytes addressed by key in one bucket (an Azure container).

    Keys are 1 to 1024 UTF-8 bytes of ``/``-separated segments: no leading
    ``/``, no trailing ``.``, no empty, ``.`` or ``..`` segment, and no control
    character or backslash. Metadata names match ``[a-z][a-z0-9_]*`` and values
    are non-empty printable ASCII; names and values total at most 2048 bytes.
    Invalid arguments raise ``TypeError`` or ``ValueError`` before any provider
    call.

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
    ``write_if_version_matches`` with the stat's version. Any write after the
    ``stat`` that changes the bytes makes the conditional write refuse.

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
        that the object exists.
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
