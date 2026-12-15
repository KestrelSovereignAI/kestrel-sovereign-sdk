"""Provider-neutral object storage: one ObjectStore protocol, three backends.

An ``ObjectStore`` stores bytes by key in one bucket (an Azure container). Its
reads report an :class:`ObjectStat` whose ``version`` is opaque and compared for
equality only. Its conditional writes, ``save_if_absent`` and
``write_if_version_matches``, refuse by name when their precondition fails;
single-writer protocols such as a deploy lock are built on them.

Each backend lives in its own module and imports its client library only when
it is constructed, so importing this package loads none of them:

- ``kestrel_sdk.objectstore.gcs.GCSObjectStore``, extra ``[gcs]``
- ``kestrel_sdk.objectstore.azure_blob.AzureBlobObjectStore``, extra ``[azure]``
- ``kestrel_sdk.objectstore.s3.S3ObjectStore``, extra ``[s3]``

A backend constructed without its extra raises ``MissingExtraError`` naming
the extra. No backend defaults to a named bucket: an unset bucket raises
``BucketNotConfiguredError``.

Import rule (architect ruling rv-4412-2)
----------------------------------------
Every non-backend module in this package imports only the standard library and
its own package, by relative import. The package directory can be lifted into
its own distribution under a different top-level name with no source edit.
Backend modules import the standard library, this package (relatively) and
their own extra's client library, inside the backend module. The SDK's tests
enforce both, statically and by loading this directory under another name
behind an import hook that refuses everything outside the standard library.

Move-out triggers. On any of these, this package moves to its own distribution
and ``kestrel_sdk.objectstore`` becomes a re-export of it:

- T1: something that cannot take pydantic needs the types (a dependency-free
  wheel, or an image built from a pinned minimal set);
- T2: the SDK's base dependencies grow beyond pydantic and idna;
- T3: a frinz-catalog release is forced or blocked by an SDK minor that did not
  touch objectstore.
"""

from .errors import (
    BucketNotConfiguredError,
    ConditionalWriteRefusedError,
    MissingExtraError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    ObjectStoreError,
    VersionMismatchError,
)
from .models import ObjectStat
from .protocol import ObjectStore

__all__ = [
    "BucketNotConfiguredError",
    "ConditionalWriteRefusedError",
    "MissingExtraError",
    "ObjectAlreadyExistsError",
    "ObjectNotFoundError",
    "ObjectStat",
    "ObjectStore",
    "ObjectStoreError",
    "VersionMismatchError",
]
