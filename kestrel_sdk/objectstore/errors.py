"""Named errors of the ObjectStore contract.

Only conditions the contract defines are raised as these errors. Any other
provider failure (authentication, network, throttling, a missing bucket on
write) propagates unchanged from the provider's client library.
"""

from __future__ import annotations


class ObjectStoreError(Exception):
    """Base class for every error raised by ``kestrel_sdk.objectstore``."""


class ObjectNotFoundError(ObjectStoreError):
    """No object is stored at the key."""

    def __init__(self, key: str) -> None:
        super().__init__(f"no object is stored at key {key!r}")
        self.key = key


class ConditionalWriteRefusedError(ObjectStoreError):
    """A conditional write was refused because its precondition did not hold."""

    def __init__(self, key: str, message: str) -> None:
        super().__init__(message)
        self.key = key


class ObjectAlreadyExistsError(ConditionalWriteRefusedError):
    """``save_if_absent`` refused: an object is already stored at the key."""

    def __init__(self, key: str) -> None:
        super().__init__(key, f"save_if_absent refused: an object already exists at key {key!r}")


class VersionMismatchError(ConditionalWriteRefusedError):
    """``write_if_version_matches`` refused: the stored version differs.

    This includes the case where no object is stored at the key.
    """

    def __init__(self, key: str, expected_version: str) -> None:
        super().__init__(
            key,
            f"write_if_version_matches refused: the object at key {key!r} is not "
            f"at the expected version {expected_version!r}",
        )
        self.expected_version = expected_version


class BucketNotConfiguredError(ObjectStoreError):
    """A backend was constructed without a bucket (or Azure container).

    No backend defaults to a named bucket: an unset bucket is refused.
    """

    def __init__(self, backend: str, noun: str = "bucket") -> None:
        super().__init__(
            f"{backend} has no {noun} configured; no backend defaults to a named {noun}"
        )
        self.backend = backend


class MissingExtraError(ObjectStoreError, ImportError):
    """A backend's client library is not installed: install its extra."""

    def __init__(self, *, backend: str, extra: str, library: str, missing_module: str | None) -> None:
        detail = f"; module {missing_module!r} was not found" if missing_module else ""
        super().__init__(
            f"{backend} needs the [{extra}] extra, which installs {library}{detail}"
        )
        self.backend = backend
        self.extra = extra
        self.library = library
