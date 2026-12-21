"""Portable fixtures for the existing Core/Frinz native stream framing."""

from importlib.resources import files
import json

import pytest
from pydantic import ValidationError

from kestrel_sdk.native_conversation import (
    CONTRACT_VERSION,
    ContinueConversationRequest,
    ConversationHistory,
    NativeConversationDecoder,
    NativeStreamDecodeError,
    decode_stream_request_id,
    native_conversation_schema,
)


_FIXTURES = json.loads(
    files("kestrel_sdk.testing").joinpath("fixtures", "native_conversation_v1.json").read_text("utf-8")
)


def _events(chunks: list[bytes]) -> list[dict]:
    decoder = NativeConversationDecoder(max_control_bytes=16384)
    frames = [event for chunk in chunks for event in decoder.feed(chunk)]
    frames.extend(decoder.finish())
    # Merge neighboring text because chunk boundaries are not message boundaries.
    result: list[dict] = []
    for frame in frames:
        if frame.kind == "text" and result and result[-1]["kind"] == "text":
            result[-1]["text"] += frame.text
        else:
            result.append(frame.model_dump())
    return result


@pytest.mark.parametrize("case", _FIXTURES["streams"], ids=lambda case: case["name"])
def test_stream_golden_fixtures_on_every_byte_boundary(case):
    wire = case["wire"].encode("utf-8")
    # Split even inside the multi-byte emoji, opening prefix and closing control.
    for chunks in ([wire[:index], wire[index:]] for index in range(len(wire) + 1)):
        if "error" in case:
            with pytest.raises(NativeStreamDecodeError, match=case["error"]):
                _events(chunks)
        else:
            assert _events(chunks) == case["events"]
            assert case["terminal_observation"] == "not_proven_by_eof"
    if "events" in case:
        assert _events([bytes((byte,)) for byte in wire]) == case["events"]


@pytest.mark.parametrize(
    "wire",
    [
        b'\x1eKESTREL:RETRACT:{"request_id": ["bad"]}\x1e',
        b'\x1eKESTREL:REVISE:{"index":"3","tool_call_id":null,"tool_name":null}\x1e',
        b'\x1eKESTREL:REVISE:not-json\x1e',
    ],
)
def test_bad_known_frame_poisoned_without_echo_or_new_output(wire):
    decoder = NativeConversationDecoder(max_control_bytes=512)
    with pytest.raises(NativeStreamDecodeError, match="^Invalid native conversation control payload$"):
        decoder.feed(wire)
    with pytest.raises(NativeStreamDecodeError, match="decoder is closed"):
        decoder.feed(b"Cannot render")


@pytest.mark.parametrize("wire", [b"\xff", b"\xf0\x9f"])
def test_invalid_or_truncated_utf8_is_not_replaced(wire):
    with pytest.raises(NativeStreamDecodeError, match="^Invalid UTF-8 in native conversation stream$"):
        _events([wire])


def test_buffer_limit_applies_across_network_chunks():
    decoder = NativeConversationDecoder(max_control_bytes=4)
    assert decoder.feed(b"\x1eKESTREL:REV") == []
    assert decoder.feed(b"ISE:{\"ab") == []
    with pytest.raises(NativeStreamDecodeError, match="control exceeds client limit"):
        decoder.feed(b'c"\x1e')


def test_control_limit_counts_utf8_bytes_not_characters():
    decoder = NativeConversationDecoder(max_control_bytes=3)
    with pytest.raises(NativeStreamDecodeError, match="control exceeds client limit"):
        decoder.feed("\x1eKESTREL:REVISE:👋\x1e".encode())


def test_deferred_controls_are_discarded_even_when_larger_than_the_buffer():
    decoder = NativeConversationDecoder(max_control_bytes=64)
    prefix, suffix = b'{"type":"example","data":"', b'"}'
    payload = prefix + b"x" * (16384 - len(prefix) - len(suffix)) + suffix
    assert len(payload) == 16384
    assert [event.model_dump() for event in decoder.feed(b"A\x1eKESTREL:PART:")] == [
        {"kind": "text", "text": "A"},
    ]
    assert decoder.feed(payload) == []
    assert [event.model_dump() for event in decoder.feed(b"\x1eB")] == [{"kind": "text", "text": "B"}]
    assert decoder.finish() == []
    with pytest.raises(NativeStreamDecodeError, match="decoder is closed"):
        decoder.feed(b"late")


def test_request_header_identity_is_decoded_once_for_retraction():
    assert decode_stream_request_id("a%2Fb%20%C3%A1%252F") == "a/b á%2F"
    assert decode_stream_request_id("a%2Bb") == "a+b"
    assert decode_stream_request_id("%20") == " "
    assert decode_stream_request_id("%F0%9F%91%8B" * 256) == "👋" * 256
    request = ContinueConversationRequest.model_validate({
        "input": "Oi", "session_id": "sess_example", "request_id": "a/b",
    })
    assert request.request_id == "a/b"


@pytest.mark.parametrize("header", ["", "%FF", "%", "%2", "a+b", "a/b", "á", "a" * 257])
def test_request_header_rejects_out_of_contract_wire_forms(header):
    with pytest.raises(NativeStreamDecodeError, match="Invalid native conversation request header"):
        decode_stream_request_id(header)


@pytest.mark.parametrize("limit", [False, 0, -1, 3.0])
def test_client_limit_must_be_positive_integer(limit):
    with pytest.raises(ValueError, match="positive integer"):
        NativeConversationDecoder(max_control_bytes=limit)


def test_history_preserves_roles_and_does_not_promote_host_decorations():
    stored = ConversationHistory.model_validate(_FIXTURES["history"])
    assert stored.session_id == "sess_example"
    assert stored.encrypted_at_rest is True
    assert [message.role for message in stored.messages] == ["user", "operator_notice", "assistant"]
    assert not {"model", "metadata", "sender"} & stored.messages[2].model_dump().keys()


@pytest.mark.parametrize("session_id", ["42", "sess_example", "93ff5ae3-976b-4f20-a133-ba7157382967"])
def test_continuation_preserves_opaque_session_ids(session_id):
    request = ContinueConversationRequest.model_validate({**_FIXTURES["continue_request"], "session_id": session_id})
    assert request.session_id == session_id
    assert request.model_dump()["input"] == "Vamos continuar?"


@pytest.mark.parametrize("session_id", [None, False, 42, "", "  \t", ["sess_example"]])
def test_continuation_rejects_missing_or_non_string_identity(session_id):
    with pytest.raises(ValidationError):
        ContinueConversationRequest.model_validate({**_FIXTURES["continue_request"], "session_id": session_id})


def test_json_schema_has_canonical_refs_and_requires_explicit_tags():
    bundle = native_conversation_schema()
    assert bundle["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert CONTRACT_VERSION == _FIXTURES["contract_version"]
    definitions = bundle["$defs"]
    assert definitions["ContinueConversationRequest"]["required"] == ["input", "session_id"]
    assert "discriminator" not in definitions["StreamEvent"]
    assert {member["$ref"] for member in definitions["StreamEvent"]["oneOf"]} == {
        "#/$defs/StreamRetract", "#/$defs/StreamRevise", "#/$defs/StreamText",
    }
    for model in ("StreamRetract", "StreamRevise", "StreamText"):
        assert "kind" in definitions[model]["required"]
