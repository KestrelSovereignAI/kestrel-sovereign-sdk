"""Shared models for channel adapter packages."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from types import MappingProxyType
from typing import Any


class MessageDirection(str, Enum):
    """Direction of a channel message."""

    INBOUND = "inbound"
    OUTBOUND = "outbound"


class DeliveryStatus(str, Enum):
    """Result state for a channel send attempt."""

    SUCCESS = "success"
    FAILURE = "failure"
    PENDING = "pending"


_SCHEME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_MAX_IDENTITY_LENGTH = 512
_MAX_METHOD_LENGTH = 64
_MAX_REFERENCE_LENGTH = 1024
_MAX_EVIDENCE_ENTRIES = 16
_MAX_EVIDENCE_KEY_LENGTH = 64
_MAX_EVIDENCE_VALUE_LENGTH = 4096
_VERIFIED_SENDER_FIELDS = frozenset(
    {"scheme", "identity", "method", "evidence", "reference"}
)
_REQUIRED_VERIFIED_SENDER_FIELDS = _VERIFIED_SENDER_FIELDS - {"reference"}


def _validated_scheme(value: object, field_name: str) -> str:
    """Return ``value`` if it is a scheme token; never echo it."""

    if type(value) is not str or not _SCHEME.fullmatch(value):
        raise ValueError(
            f"{field_name} must be a lowercase token of at most 32 characters "
            "matching [a-z][a-z0-9_-]*"
        )
    return value


def _verified_text(value: object, field_name: str, max_length: int) -> str:
    """Return ``value`` if it is bounded printable text; never echo it."""

    if (
        type(value) is not str
        or not value
        or len(value) > max_length
        or value != value.strip()
        or not value.isprintable()
    ):
        raise ValueError(
            f"{field_name} must be a non-empty printable string of at most "
            f"{max_length} characters without surrounding whitespace"
        )
    return value


class _FrozenEvidence(Mapping[str, str]):
    """Read-only string-to-string evidence that copies and pickles as itself.

    ``MappingProxyType`` is read-only too, but it cannot be deep-copied, so
    ``dataclasses.asdict`` and ``astuple`` raised on any record holding one.
    This view is built once in ``__new__`` (there is no ``__init__`` to call
    again), pickles by rebuilding from a plain copy, and deep-copies to a
    plain ``dict``, so ``asdict`` output stays JSON-serializable.
    """

    __slots__ = ("_entries",)

    def __new__(cls, entries: Mapping[str, str]) -> _FrozenEvidence:
        self = super().__new__(cls)
        object.__setattr__(self, "_entries", MappingProxyType(dict(entries)))
        return self

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("evidence is read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("evidence is read-only")

    def __getitem__(self, key: str) -> str:
        return self._entries[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({dict(self._entries)!r})"

    def __reduce__(self) -> tuple[type[_FrozenEvidence], tuple[dict[str, str]]]:
        return (type(self), (dict(self._entries),))

    def __deepcopy__(self, memo: dict[int, Any]) -> dict[str, str]:
        return dict(self._entries)


@dataclass(frozen=True, slots=True)
class VerifiedSender:
    """What a channel transport proved about who sent one message.

    The record is a fact about transport evidence, never a verdict. It has no
    field for trust, standing, principal or "is Sovereign": deciding who a
    sender is belongs to the host, which resolves the record to a principal.
    Adapters never decide who the Sovereign is.

    - ``scheme``: lowercase token naming the identity namespace, such as
      ``telegram``, ``email`` or ``did`` (``[a-z][a-z0-9_-]*``, at most 32).
    - ``identity``: the channel identity the transport proved (at most 512).
    - ``method``: how the transport proved it (at most 64).
    - ``evidence``: one to 16 string-to-string entries holding what proves it
      (keys at most 64, values at most 4096). Construction copies the mapping
      into a read-only view, so neither the record nor the caller's mapping
      can change it afterwards.
    - ``reference``: optional identifier of the message, such as an email
      Message-ID (at most 1024). A sender controls it, so it is never evidence.

    Every string must be non-empty, ``str.isprintable()``, within its bound and
    without surrounding whitespace; nothing is normalized. Anything else raises
    ``ValueError`` whose message names the field but never the value.
    Printable is not unambiguous: lookalike characters and some invisible ones
    (such as a Hangul filler) pass. A host must match identities exactly and
    must never treat how an identity renders as evidence of who it is.

    :class:`ChannelMessage` accepts only this exact type, never a subclass,
    so no subclass can add a verdict to a message's record. Subclassing also
    raises ``TypeError`` as a courtesy, though a cooperating base class can
    get around that.

    Any code can construct this record, so holding one proves nothing. The
    host accepts it only from the adapter registered for its ``scheme`` and
    strips it from every ingress deserialized from outside the process; see
    :meth:`ChannelMessage.from_dict`.
    """

    scheme: str
    identity: str
    method: str
    evidence: Mapping[str, str]
    reference: str | None = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        raise TypeError("VerifiedSender cannot be subclassed")

    def __post_init__(self) -> None:
        _validated_scheme(self.scheme, "scheme")
        _verified_text(self.identity, "identity", _MAX_IDENTITY_LENGTH)
        _verified_text(self.method, "method", _MAX_METHOD_LENGTH)
        if not isinstance(self.evidence, Mapping):
            raise ValueError("evidence must be a mapping of strings to strings")
        evidence = dict(self.evidence)
        if not 1 <= len(evidence) <= _MAX_EVIDENCE_ENTRIES:
            raise ValueError(
                f"evidence must hold between 1 and {_MAX_EVIDENCE_ENTRIES} entries"
            )
        for key, value in evidence.items():
            _verified_text(key, "evidence key", _MAX_EVIDENCE_KEY_LENGTH)
            _verified_text(value, "evidence value", _MAX_EVIDENCE_VALUE_LENGTH)
        object.__setattr__(self, "evidence", _FrozenEvidence(evidence))
        if self.reference is not None:
            _verified_text(self.reference, "reference", _MAX_REFERENCE_LENGTH)

    def __hash__(self) -> int:
        return hash(
            (
                self.scheme,
                self.identity,
                self.method,
                frozenset(self.evidence.items()),
                self.reference,
            )
        )

    def __reduce__(self) -> tuple[type[VerifiedSender], tuple[Any, ...]]:
        # Rebuild through the validating constructor from a plain copy, so a
        # pickled record cannot skip validation.
        return (
            type(self),
            (
                self.scheme,
                self.identity,
                self.method,
                dict(self.evidence),
                self.reference,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-shaped dictionary with a plain ``evidence`` dict."""

        return {
            "scheme": self.scheme,
            "identity": self.identity,
            "method": self.method,
            "evidence": dict(self.evidence),
            "reference": self.reference,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VerifiedSender:
        """Parse a record produced by :meth:`to_dict`, or raise ``ValueError``.

        ``reference`` may be absent. A missing required field, an unknown
        field (such as a smuggled verdict) or any invalid value is refused.
        """

        if not isinstance(data, Mapping):
            raise ValueError("verified_sender must be a mapping")
        keys = set(data)
        if not keys <= _VERIFIED_SENDER_FIELDS:
            raise ValueError("verified_sender has unknown fields")
        if not _REQUIRED_VERIFIED_SENDER_FIELDS <= keys:
            raise ValueError(
                "verified_sender requires scheme, identity, method and evidence"
            )
        return cls(
            scheme=data["scheme"],
            identity=data["identity"],
            method=data["method"],
            evidence=data["evidence"],
            reference=data.get("reference"),
        )


@dataclass
class ChannelMessage:
    """Inbound or outbound message carried by a channel adapter.

    ``verified_sender`` is set only by the adapter whose transport proved the
    sender; it is ``None`` otherwise. Any code can set it, so the host accepts
    it only from the adapter registered for its scheme. :meth:`from_dict`
    strips it unless the caller names the one scheme it accepts. ``repr`` and
    ``dataclasses.asdict`` include the record's evidence values, so a host
    that logs whole messages logs evidence too.
    """

    channel_type: str
    direction: MessageDirection
    sender: str
    recipient: str
    content: str
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = field(default_factory=dict)
    agent_id: str = ""
    # Keyword-only, so a subclass that adds its own fields keeps its
    # positional constructor order unchanged.
    verified_sender: VerifiedSender | None = field(default=None, kw_only=True)

    def __setattr__(self, name: str, value: Any) -> None:
        # Checked on every assignment, not only at construction, and by exact
        # type, so neither a later assignment nor a subclass gets a record in.
        if (
            name == "verified_sender"
            and value is not None
            and type(value) is not VerifiedSender
        ):
            raise TypeError("verified_sender must be a VerifiedSender or None")
        object.__setattr__(self, name, value)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a stable JSON-shaped dictionary.

        ``verified_sender`` is emitted as a dictionary, or ``None``.
        """

        return {
            "id": self.id,
            "channel_type": self.channel_type,
            "direction": self.direction.value,
            "sender": self.sender,
            "recipient": self.recipient,
            "content": self.content,
            "timestamp": self.timestamp.isoformat(),
            "metadata": self.metadata,
            "agent_id": self.agent_id,
            "verified_sender": (
                None if self.verified_sender is None else self.verified_sender.to_dict()
            ),
        }

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        *,
        accept_verified_sender_scheme: str | None = None,
    ) -> "ChannelMessage":
        """Deserialize from a dictionary, ignoring unknown keys.

        Fails closed on ``verified_sender``: by default it is stripped, so the
        message has ``verified_sender=None`` even when ``data`` carries a
        well-formed record. Every ingress deserialized from outside the
        process (bridge, webhook, API JSON) gets the strip without asking.

        Only a caller that names the scheme it accepts, which the host does
        only on the path of the adapter registered for that scheme, has the
        record parsed. Then a malformed record, or a record of any other
        scheme, raises ``ValueError`` and is never dropped. The accepted
        scheme must be a scheme token: anything but a string raises
        ``TypeError``, and a malformed string raises ``ValueError``.
        """

        if accept_verified_sender_scheme is not None:
            if type(accept_verified_sender_scheme) is not str:
                raise TypeError("accept_verified_sender_scheme must be a str or None")
            _validated_scheme(
                accept_verified_sender_scheme, "accept_verified_sender_scheme"
            )
        payload = dict(data)
        verified_sender = payload.pop("verified_sender", None)
        if accept_verified_sender_scheme is not None and verified_sender is not None:
            if type(verified_sender) is not VerifiedSender:
                verified_sender = VerifiedSender.from_dict(verified_sender)
            if verified_sender.scheme != accept_verified_sender_scheme:
                raise ValueError(
                    "verified_sender scheme is not the scheme this caller accepts"
                )
            payload["verified_sender"] = verified_sender
        if not isinstance(payload.get("direction"), MessageDirection):
            payload["direction"] = MessageDirection(payload["direction"])
        timestamp = payload.get("timestamp")
        if isinstance(timestamp, str):
            payload["timestamp"] = datetime.fromisoformat(timestamp)
        fields = cls.__dataclass_fields__.keys()
        return cls(**{key: value for key, value in payload.items() if key in fields})


@dataclass
class DeliveryReceipt:
    """Result of sending a message through a channel adapter."""

    message_id: str
    status: DeliveryStatus
    channel_type: str
    error: str | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a stable JSON-shaped dictionary."""

        return {
            "message_id": self.message_id,
            "status": self.status.value,
            "channel_type": self.channel_type,
            "error": self.error,
            "timestamp": self.timestamp.isoformat(),
        }


@dataclass
class ChannelConfig:
    """Per-agent configuration for one messaging channel."""

    channel_type: str
    agent_id: str = ""
    enabled: bool = True
    api_key: str | None = None
    allowed_senders: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def is_sender_allowed(self, sender: str) -> bool:
        """Return whether ``sender`` may send inbound messages."""

        return not self.allowed_senders or sender in self.allowed_senders

    def to_dict(self) -> dict[str, Any]:
        """Serialize without exposing secret material."""

        data = asdict(self)
        data.pop("api_key", None)
        data["has_api_key"] = self.api_key is not None
        return data


MessageCallback = Callable[[ChannelMessage], Awaitable[None]]
