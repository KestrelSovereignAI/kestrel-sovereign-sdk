"""Value types of the ObjectStore contract."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class ObjectStat:
    """What a backend reports about one stored object.

    ``version`` is opaque. Compare it for equality only and pass it back
    unchanged to ``write_if_version_matches``; never parse or order it. Its
    form differs by backend (a GCS generation, an Azure or S3 ETag).

    A write that changes an object's bytes always changes its version. A write
    that keeps the bytes may keep the version, and a write that stores earlier
    bytes again may bring back their version, because S3 derives its ETag from
    the content (see ``ObjectStore.versions_unique_per_write``). A conditional
    writer must therefore keep the state it relies on in the bytes, not only
    in metadata.

    ``size`` is the stored length in bytes. ``metadata`` is the object's user
    metadata, read-only.
    """

    version: str
    size: int
    metadata: Mapping[str, str]

    def __post_init__(self) -> None:
        if not isinstance(self.version, str):
            raise TypeError("ObjectStat.version must be a str")
        if not self.version:
            raise ValueError("ObjectStat.version must not be empty")
        if type(self.size) is not int:
            raise TypeError("ObjectStat.size must be an int")
        if self.size < 0:
            raise ValueError("ObjectStat.size must not be negative")
        if not isinstance(self.metadata, Mapping):
            raise TypeError("ObjectStat.metadata must be a mapping")
        metadata = dict(self.metadata)
        if not all(isinstance(name, str) and isinstance(value, str) for name, value in metadata.items()):
            raise TypeError("ObjectStat.metadata must map str to str")
        object.__setattr__(self, "metadata", MappingProxyType(metadata))

    def __hash__(self) -> int:
        return hash((self.version, self.size, frozenset(self.metadata.items())))
