"""Contract for the native Core agent stream and conversation read surface.

This module owns wire decoding, not host routing, authorization, rendering or
completion. Hosts and their adapters decide whether a request is authorized.
"""

from __future__ import annotations

import codecs
import re
from typing import Annotated, Literal
from urllib.parse import unquote

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError


CONTRACT_VERSION = 1
STREAM_MEDIA_TYPE = "text/plain"
SESSION_ID_HEADER = "X-Session-Id"
REQUEST_ID_HEADER = "X-Request-ID"
_SEPARATOR = "\x1e"
_PREFIXES = {
    f"{_SEPARATOR}KESTREL:{name}:": name
    for name in ("REVISE", "RETRACT", "THINK", "TOOL", "PART")
}
_OBSERVED = frozenset(("REVISE", "RETRACT"))
_LONGEST_PREFIX = max(map(len, _PREFIXES))
_INVOCATION_HEADER = re.compile(r"(?:[A-Za-z0-9._~-]|%[A-Fa-f0-9]{2})+")

# The host resolves these opaque identifiers. Core can return UUIDs, sess_*
# identifiers and stringified legacy row IDs. Do not impose a UUID grammar.
# Use an explicit portable character class; regex engines disagree on \s.
OpaqueId = Annotated[str, StringConstraints(pattern=r"[^ \t\r\n\f\x0b]")]
InvocationId = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class ContinueConversationRequest(_Record):
    """The body subset for continuing an explicitly selected session."""

    input: str = Field(repr=False)
    session_id: OpaqueId = Field(repr=False)
    request_id: InvocationId | None = Field(default=None, repr=False)


class ConversationMessage(_Record):
    """Stable history fields; omit unrelated or newer host decorations."""

    model_config = ConfigDict(extra="ignore")

    id: str | int
    role: str
    content: str = Field(repr=False)
    encrypted: bool
    created_at: str


class ConversationHistory(_Record):
    """The existing read response shared by Core and the Frinz bridge."""

    model_config = ConfigDict(extra="ignore")

    session_id: OpaqueId = Field(repr=False)
    messages: list[ConversationMessage] = Field(repr=False)
    message_count: int = Field(ge=0)
    encrypted_at_rest: bool
    showing_decrypted: bool


class RevisePayload(_Record):
    """Pre-tool/post-tool boundary; the provider's index is not a sequence."""

    model_config = ConfigDict(extra="ignore")

    index: int
    tool_call_id: str | None = Field(repr=False)
    tool_name: str | None = Field(repr=False)


class RetractPayload(_Record):
    """Retraction addresses only the invocation named in the control frame."""

    model_config = ConfigDict(extra="ignore")

    request_id: InvocationId = Field(repr=False)


class StreamText(_Record):
    kind: Literal["text"]
    text: str = Field(repr=False)


class StreamRevise(_Record):
    kind: Literal["revise"]
    payload: RevisePayload


class StreamRetract(_Record):
    kind: Literal["retract"]
    payload: RetractPayload


StreamEvent = Annotated[StreamText | StreamRevise | StreamRetract, Field(discriminator="kind")]
_stream_event_schema = TypeAdapter(StreamEvent)


def native_conversation_schema() -> dict[str, object]:
    """Export canonical schemas for code generation in other languages."""

    schemas, bundle = TypeAdapter.json_schemas([
        ("ContinueConversationRequest", "validation", TypeAdapter(ContinueConversationRequest)),
        ("ConversationHistory", "validation", TypeAdapter(ConversationHistory)),
        ("StreamEvent", "validation", _stream_event_schema),
    ])
    bundle["$defs"]["StreamEvent"] = schemas[("StreamEvent", "validation")]
    # The union is already described by oneOf plus literal kind properties.
    # Avoid optional, non-JSON-Schema keywords in strict consumer validators.
    bundle["$defs"]["StreamEvent"].pop("discriminator", None)
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **bundle}


def decode_stream_request_id(header_value: str) -> str:
    """Decode the Core response header once; RETRACT carries the unencoded ID."""

    if not isinstance(header_value, str) or not 1 <= len(header_value) <= 3072 or not _INVOCATION_HEADER.fullmatch(header_value):
        raise NativeStreamDecodeError("Invalid native conversation request header")
    try:
        decoded = unquote(header_value, errors="strict")
    except UnicodeDecodeError:
        raise NativeStreamDecodeError("Invalid native conversation request header") from None
    if not 1 <= len(decoded) <= 256:
        raise NativeStreamDecodeError("Invalid native conversation request header")
    return decoded


class NativeStreamDecodeError(ValueError):
    """The byte stream cannot be consumed safely. Messages omit wire input."""


class NativeConversationDecoder:
    """Read fragmented Core UTF-8 prose and known controls in wire order.

    ``finish`` checks the stream ended at a framing boundary; it does not
    certify success or cancellation. Legacy text/plain has no typed terminal.
    Optional or foreign controls are not assistant prose; this first slice
    consumes their framing without interpreting their payloads.
    """

    def __init__(self, *, max_control_bytes: int):
        if type(max_control_bytes) is not int or max_control_bytes < 1:
            raise ValueError("max_control_bytes must be a positive integer")
        self._limit = max_control_bytes
        self._utf8 = codecs.getincrementaldecoder("utf-8")()
        self._prefix_tail = ""
        self._control_name: str | None = None
        self._control: list[str] = []
        self._control_size = 0
        self._closed = False

    def feed(self, chunk: bytes) -> list[StreamEvent]:
        """Decode one network chunk. Text event boundaries are not semantic."""

        return self._decode(chunk, final=False)

    def finish(self) -> list[StreamEvent]:
        """Finalize observed wire syntax only, not execution or persistence."""

        return self._decode(b"", final=True)

    def _decode(self, chunk: bytes, *, final: bool) -> list[StreamEvent]:
        if self._closed:
            raise NativeStreamDecodeError("Native conversation decoder is closed")
        try:
            text = self._utf8.decode(chunk, final=final)
            events = self._assemble(text)
            if final and self._control_name is not None:
                raise NativeStreamDecodeError("Unterminated native conversation control")
            if final and self._prefix_tail:
                # A lone separator is ordinary prose. A recognizable interrupted
                # control prefix is not a visible message.
                if self._prefix_tail != _SEPARATOR:
                    raise NativeStreamDecodeError("Unterminated native conversation control")
                events.append(StreamText(kind="text", text=self._prefix_tail))
                self._prefix_tail = ""
        except UnicodeDecodeError:
            self._closed = True
            raise NativeStreamDecodeError("Invalid UTF-8 in native conversation stream") from None
        except NativeStreamDecodeError:
            self._closed = True
            raise
        self._closed = final
        return events

    def _assemble(self, text: str) -> list[StreamEvent]:
        events: list[StreamEvent] = []
        text = self._prefix_tail + text
        self._prefix_tail = ""
        start = 0
        while start < len(text):
            if self._control_name is not None:
                end = text.find(_SEPARATOR, start)
                if self._control_name in _OBSERVED:
                    piece = text[start:] if end < 0 else text[start:end]
                    if piece:
                        self._control_size += len(piece.encode("utf-8"))
                        if self._control_size > self._limit:
                            raise NativeStreamDecodeError("Native conversation control exceeds client limit")
                        self._control.append(piece)
                if end < 0:
                    break
                if self._control_name in _OBSERVED:
                    events.append(_parse_control(self._control_name, "".join(self._control)))
                self._control_name = None
                self._control.clear()
                self._control_size = 0
                start = end + 1
                continue

            sep = text.find(_SEPARATOR, start)
            if sep < 0:
                events.append(StreamText(kind="text", text=text[start:]))
                break
            if sep > start:
                events.append(StreamText(kind="text", text=text[start:sep]))
            for prefix, name in _PREFIXES.items():
                if text.startswith(prefix, sep):
                    self._control_name = name
                    start = sep + len(prefix)
                    break
            else:
                if len(text) - sep < _LONGEST_PREFIX and any(
                    prefix.startswith(text[sep:]) for prefix in _PREFIXES
                ):
                    self._prefix_tail = text[sep:]
                    break
                events.append(StreamText(kind="text", text=_SEPARATOR))
                start = sep + 1
        return events


def _parse_control(name: str, payload: str) -> StreamRevise | StreamRetract:
    try:
        if name == "REVISE":
            return StreamRevise(kind="revise", payload=RevisePayload.model_validate_json(payload))
        return StreamRetract(kind="retract", payload=RetractPayload.model_validate_json(payload))
    except ValidationError:
        raise NativeStreamDecodeError("Invalid native conversation control payload") from None
