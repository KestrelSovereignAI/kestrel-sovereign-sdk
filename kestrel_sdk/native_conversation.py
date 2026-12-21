"""Contract for the native Core agent stream and conversation read surface.

This module owns wire decoding, not host routing, authorization, rendering or
completion. Hosts and their adapters decide whether a request is authorized.
"""

from __future__ import annotations

import codecs
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError


CONTRACT_VERSION = 1
STREAM_MEDIA_TYPE = "text/plain"
SESSION_ID_HEADER = "X-Session-Id"
_SEPARATOR = "\x1e"
_NAMESPACE = "KESTREL:"
_REVISE = "REVISE"
_RETRACT = "RETRACT"

# The host resolves these opaque identifiers. Core can return UUIDs, sess_*
# identifiers and stringified legacy row IDs. Do not impose a UUID grammar.
OpaqueId = Annotated[str, StringConstraints(pattern=r"\S")]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class ContinueConversationRequest(_Record):
    """The body subset for continuing an explicitly selected session."""

    input: str = Field(repr=False)
    session_id: OpaqueId = Field(repr=False)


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

    index: int
    tool_call_id: str | None = Field(repr=False)
    tool_name: str | None = Field(repr=False)


class RetractPayload(_Record):
    """Retraction addresses only the invocation named in the control frame."""

    request_id: OpaqueId = Field(repr=False)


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
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "x-kestrel-contract-version": CONTRACT_VERSION,
        **bundle,
    }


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
        self._control: list[str] | None = None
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
            if final and self._control is not None:
                raise NativeStreamDecodeError("Unterminated native conversation control")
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
        for index, piece in enumerate(text.split(_SEPARATOR)):
            if index:
                if self._control is None:
                    self._control = []
                else:
                    control = _parse_control("".join(self._control))
                    if control is not None:
                        events.append(control)
                    self._control = None
                    self._control_size = 0

            if not piece:
                continue
            if self._control is None:
                events.append(StreamText(kind="text", text=piece))
            else:
                self._control_size += len(piece.encode("utf-8"))
                if self._control_size > self._limit:
                    raise NativeStreamDecodeError("Native conversation control exceeds client limit")
                self._control.append(piece)
        return events


def _parse_control(frame: str) -> StreamRevise | StreamRetract | None:
    if not frame.startswith(_NAMESPACE):
        return None
    name, _, payload = frame[len(_NAMESPACE):].partition(":")
    try:
        if name == _REVISE:
            return StreamRevise(kind="revise", payload=RevisePayload.model_validate_json(payload))
        if name == _RETRACT:
            return StreamRetract(kind="retract", payload=RetractPayload.model_validate_json(payload))
    except ValidationError:
        raise NativeStreamDecodeError("Invalid native conversation control payload") from None
    return None
