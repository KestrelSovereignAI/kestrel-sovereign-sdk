"""Argument rules shared by every backend.

Keys, metadata and content types are restricted to forms every backend stores
and returns unchanged, so one key addresses the same object on GCS, Azure Blob
and S3.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from datetime import timedelta
from types import MappingProxyType

from .errors import BucketNotConfiguredError

MAX_KEY_BYTES = 1024
"""GCS and S3 limit object names to 1024 UTF-8 bytes; Azure to 1024 characters."""

MAX_KEY_SEGMENTS = 254
"""Azure's limit on a blob name's ``/``-separated segments; GCS and S3 have none.

Applied to every backend, so one key is valid on GCS, S3 and Azure alike. It
is the limit of an Azure account without a hierarchical namespace. One with a
hierarchical namespace allows 63, counting its account and container, which
this rule does not cover.
"""

MAX_METADATA_BYTES = 2048
"""S3's limit on user metadata, the smallest of the three providers."""

MAX_PRESIGNED_LIFETIME = timedelta(days=7)
"""The longest lifetime GCS V4, S3 SigV4 and Azure user-delegation SAS all accept."""

DEFAULT_CONTENT_TYPE = "application/octet-stream"

_METADATA_NAME = re.compile(r"[a-z][a-z0-9_]*")
"""Lower case so S3's lower-casing is lossless; no hyphen, which Azure refuses."""

_NOT_IN_A_VERSION_TAG = frozenset('*,"')
"""An HTTP condition's wildcard, list separator and tag delimiter."""


def require_bucket(value: object, *, backend: str, noun: str = "bucket") -> str:
    """Return the configured bucket name, refusing an unset one by name."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise BucketNotConfiguredError(backend, noun)
    if not isinstance(value, str):
        raise TypeError(f"{backend} {noun} must be a str")
    if any(char.isspace() or char in "/\\" or _is_control(char) for char in value):
        raise ValueError(f"{backend} {noun} name {value!r} is malformed")
    return value


def require_key(value: object) -> str:
    """Return ``value`` if it is a valid object key.

    A key is 1 to 1024 UTF-8 bytes of at most 254 ``/``-separated segments.
    It does not start with ``/`` or end with ``.``; no segment is empty, ``.``
    or ``..``; and it contains no control character or backslash.
    """
    key = _require_name(value, "key")
    segments = key.split("/")
    if len(segments) > MAX_KEY_SEGMENTS:
        raise ValueError(f"key must have at most {MAX_KEY_SEGMENTS} '/'-separated segments")
    if any(segment in ("", ".", "..") for segment in segments):
        raise ValueError("key segments must not be empty, '.' or '..'")
    if key.endswith("."):
        raise ValueError("key must not end with '.'")
    return key


def require_prefix(value: object) -> str:
    """Return ``value`` if it is a valid, non-empty key prefix.

    Every segment before the last follows the key rules; the last may be
    partial or empty, so ``"reports/"`` and ``"reports/2026-"`` are both valid.
    An empty prefix is refused: it would name the whole bucket.
    """
    prefix = _require_name(value, "prefix")
    if any(segment in ("", ".", "..") for segment in prefix.split("/")[:-1]):
        raise ValueError("prefix segments before the last must not be empty, '.' or '..'")
    return prefix


def require_data(value: object) -> bytes:
    if not isinstance(value, bytes):
        raise TypeError("data must be bytes")
    return value


def require_version(value: object) -> str:
    """Return ``value`` if it names exactly one version, as a backend reports it.

    Backends send the version to the provider as a precondition (Azure and S3
    as ``If-Match``, unchanged), where ``*`` matches any version, a
    ``,``-separated list matches each of its members and a ``W/`` tag is weak.
    A version is therefore one opaque tag: visible ASCII, optionally enclosed
    in one pair of double quotes, with no ``*``, ``,`` or other double quote,
    and no ``W/`` prefix. The versions GCS, Azure and S3 report have this form.
    """
    if not isinstance(value, str):
        raise TypeError("expected_version must be a str")
    if not value:
        raise ValueError("expected_version must not be empty")
    tag = value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else value
    if (
        not tag
        or value.startswith("W/")
        or any(not "!" <= char <= "~" or char in _NOT_IN_A_VERSION_TAG for char in tag)
    ):
        raise ValueError(
            f"expected_version {value!r} must be one version as a backend reported it, not a "
            "wildcard, list or weak tag: visible ASCII with no '*', ',' or inner '\"', "
            "and no 'W/' prefix"
        )
    return value


def require_content_type(value: object) -> str:
    if value is None:
        return DEFAULT_CONTENT_TYPE
    if not isinstance(value, str):
        raise TypeError("content_type must be a str")
    if not 0 < len(value) <= 255 or not _is_header_value(value) or "/" not in value:
        raise ValueError("content_type must be a type/subtype of printable ASCII, at most 255 characters")
    return value


def require_metadata(value: object) -> Mapping[str, str]:
    """Return a read-only copy of valid user metadata.

    Names match ``[a-z][a-z0-9_]*``. Values are non-empty printable ASCII
    without surrounding spaces. Names and values total at most 2048 bytes.
    """
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise TypeError("metadata must be a mapping of str to str")
    metadata = dict(value)
    total = 0
    for name, item in metadata.items():
        if not isinstance(name, str) or not isinstance(item, str):
            raise TypeError("metadata must be a mapping of str to str")
        if not _METADATA_NAME.fullmatch(name):
            raise ValueError(f"metadata name {name!r} must match [a-z][a-z0-9_]*")
        if not item or not _is_header_value(item):
            raise ValueError(
                f"metadata value for {name!r} must be non-empty printable ASCII without surrounding spaces"
            )
        total += len(name) + len(item)
    if total > MAX_METADATA_BYTES:
        raise ValueError(f"metadata names and values must total at most {MAX_METADATA_BYTES} bytes")
    return MappingProxyType(metadata)


def require_lifetime(value: object) -> int:
    """Return a presigned URL lifetime as whole seconds, from 1 second to 7 days."""
    if not isinstance(value, timedelta):
        raise TypeError("expires_in must be a datetime.timedelta")
    if value.microseconds:
        raise ValueError("expires_in must be a whole number of seconds")
    if not timedelta(seconds=1) <= value <= MAX_PRESIGNED_LIFETIME:
        raise ValueError("expires_in must be between 1 second and 7 days")
    return value.days * 86400 + value.seconds


def _require_name(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a str")
    if not value:
        raise ValueError(f"{what} must not be empty")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError(f"{what} must be encodable as UTF-8") from None
    if size > MAX_KEY_BYTES:
        raise ValueError(f"{what} must be at most {MAX_KEY_BYTES} UTF-8 bytes")
    if value.startswith("/"):
        raise ValueError(f"{what} must not start with '/'")
    if any(char == "\\" or _is_control(char) for char in value):
        raise ValueError(f"{what} must not contain a control character or backslash")
    return value


def _is_control(char: str) -> bool:
    return unicodedata.category(char) == "Cc"


def _is_header_value(value: str) -> bool:
    return all(" " <= char <= "~" for char in value) and value == value.strip()
