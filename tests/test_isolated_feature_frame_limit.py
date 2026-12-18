"""Frame size limit for the isolated-feature stdio channel (sdk#155).

asyncio's default ``StreamReader`` limit is 64 KiB, so before the explicit
limit a single larger frame raised from ``readline()`` and permanently closed
the connection at either end. These tests send frames over 64 KiB through
each end, and frames over ``MAX_FRAME_BYTES`` to check that only their own
request fails while the connection keeps serving.
"""

from __future__ import annotations

import asyncio
import io
import sys

import pytest

from kestrel_sdk.isolated_feature import (
    FRAME_TOO_LARGE_ERROR_CODE,
    HOST_INGRESS,
    MAX_FRAME_BYTES,
    MAX_HOST_INGRESS_NAME_BYTES,
    MAX_HOST_INGRESS_PAYLOAD_BYTES,
    ConfigTransitionError,
    ConfigTransitionResult,
    FrameTooLargeError,
    IsolatedFeatureClient,
    IsolatedFeatureService,
    JsonRpcError,
    JsonRpcRequest,
    JsonRpcResponse,
    ProtocolError,
    SubprocessIsolatedFeatureClient,
    decode_message,
    encode_message,
)
from kestrel_sdk.isolated_feature.service import _ThreadedStdioReader

OVER_DEFAULT_LIMIT = 100 * 1024  # over asyncio's 64 KiB default

_ECHO_SUBPROCESS = r"""
import asyncio

from kestrel_sdk.isolated_feature import IsolatedFeatureService, ToolMetadata


async def echo(arguments):
    return {"text": arguments["text"]}


async def produce(arguments):
    return {"text": "y" * arguments["size"]}


service = IsolatedFeatureService(name="frames", version="1.0.0")
service.register_tool(ToolMetadata(name="echo", description="echo", input_schema={}), echo)
service.register_tool(ToolMetadata(name="produce", description="produce", input_schema={}), produce)
asyncio.run(service.run_stdio())
"""


class _CapturingWriter:
    def __init__(self) -> None:
        self.frames: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.frames.append(data)

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass


async def _wait_for_frames(writer: _CapturingWriter, count: int) -> None:
    """Wait, with one overall deadline, until ``count`` frames were written."""

    async def frames_written() -> None:
        while len(writer.frames) < count:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(frames_written(), timeout=5)


def test_frame_limit_holds_a_maximum_host_ingress_request():
    payload = "x" * (MAX_HOST_INGRESS_PAYLOAD_BYTES - 2)  # quotes fill the rest
    frame = encode_message(
        JsonRpcRequest(
            method=HOST_INGRESS,
            params={
                "version": 1,
                "name": "n" * MAX_HOST_INGRESS_NAME_BYTES,
                "payload": payload,
            },
            id=2**63,
        )
    )
    assert len(frame) > 64 * 1024
    assert len(frame) <= MAX_FRAME_BYTES
    assert issubclass(FrameTooLargeError, ProtocolError)


@pytest.mark.asyncio
async def test_subprocess_round_trips_frames_over_64k_and_survives_oversized_ones():
    """Both real stdio ends: client subprocess pipe and service stdin reader."""
    wrapper = SubprocessIsolatedFeatureClient(
        command=[sys.executable, "-u", "-c", _ECHO_SUBPROCESS],
    )
    try:
        await wrapper.start()

        # Host -> service and service -> host frames over 64 KiB.
        text = "x" * OVER_DEFAULT_LIMIT
        assert await wrapper.call_tool("echo", {"text": text}) == {"text": text}

        # A request frame over the limit fails locally; nothing is written.
        with pytest.raises(FrameTooLargeError):
            await wrapper.call_tool("echo", {"text": "x" * MAX_FRAME_BYTES})
        assert await wrapper.call_tool("echo", {"text": "ok"}) == {"text": "ok"}

        # A response frame over the limit fails only its own request.
        with pytest.raises(FrameTooLargeError):
            await wrapper.call_tool("produce", {"size": MAX_FRAME_BYTES})
        assert await wrapper.call_tool("produce", {"size": 3}) == {"text": "yyy"}

        assert (await wrapper.health())["ready"] is True
    finally:
        await wrapper.stop()


@pytest.mark.asyncio
async def test_client_reader_skips_an_oversized_response_and_keeps_reading():
    """A non-conforming peer's oversized frame fails its request only."""
    reader = asyncio.StreamReader(limit=MAX_FRAME_BYTES)
    writer = _CapturingWriter()
    client = IsolatedFeatureClient(reader, writer)
    try:
        first = asyncio.create_task(client.request("tools/call", {"n": 1}))
        second = asyncio.create_task(client.request("tools/call", {"n": 2}))
        await _wait_for_frames(writer, 2)
        first_id = decode_message(writer.frames[0]).id
        second_id = decode_message(writer.frames[1]).id

        reader.feed_data(
            encode_message(
                JsonRpcResponse(
                    id=first_id, result={"text": "z" * (MAX_FRAME_BYTES + 10)}
                )
            )
        )
        big = "w" * OVER_DEFAULT_LIMIT
        reader.feed_data(encode_message(JsonRpcResponse(id=second_id, result=big)))

        with pytest.raises(FrameTooLargeError):
            await asyncio.wait_for(first, timeout=5)
        assert await asyncio.wait_for(second, timeout=5) == big
        assert client._closed_exc is None
    finally:
        reader.feed_eof()
        await client.close()


@pytest.mark.asyncio
async def test_service_reader_answers_an_oversized_request_and_keeps_serving():
    reader = asyncio.StreamReader(limit=MAX_FRAME_BYTES)
    writer = _CapturingWriter()
    service = IsolatedFeatureService(name="frames", version="1.0.0")
    serving = asyncio.create_task(service.serve(reader, writer))
    try:
        reader.feed_data(
            encode_message(
                JsonRpcRequest(
                    method="tools/call",
                    params={"name": "x", "arguments": {"t": "z" * MAX_FRAME_BYTES}},
                    id=7,
                )
            )
        )
        reader.feed_data(encode_message(JsonRpcRequest(method="health", id=8)))
        await _wait_for_frames(writer, 2)

        oversized, health = (decode_message(frame) for frame in writer.frames)
        assert oversized.id == 7
        assert oversized.error is not None
        assert "size limit" in oversized.error.message
        assert health.id == 8
        assert health.error is None
        assert not serving.done()
    finally:
        reader.feed_eof()
        await asyncio.wait_for(serving, timeout=5)


@pytest.mark.asyncio
async def test_windows_stdio_reader_bounds_and_skips_an_oversized_line():
    oversized = encode_message(
        JsonRpcRequest(method="tools/call", params={"t": "z" * MAX_FRAME_BYTES}, id=3)
    )
    over_default = encode_message(
        JsonRpcRequest(
            method="tools/call", params={"t": "q" * OVER_DEFAULT_LIMIT}, id=4
        )
    )
    reader = _ThreadedStdioReader(io.BytesIO(oversized + over_default))
    try:
        with pytest.raises(FrameTooLargeError) as raised:
            await asyncio.wait_for(reader.readline(), timeout=5)
        assert raised.value.request_id == 3
        assert await asyncio.wait_for(reader.readline(), timeout=5) == over_default
        assert await asyncio.wait_for(reader.readline(), timeout=5) == b""
    finally:
        reader.close()


@pytest.mark.asyncio
async def test_default_limit_readers_still_accept_frames_up_to_the_wire_limit():
    """The wire limit does not depend on the reader's own 64 KiB buffer limit."""
    big = "w" * OVER_DEFAULT_LIMIT

    reader = asyncio.StreamReader()  # asyncio's default limit
    writer = _CapturingWriter()
    client = IsolatedFeatureClient(reader, writer)
    try:
        call = asyncio.create_task(client.request("tools/call", {"n": 1}))
        await _wait_for_frames(writer, 1)
        request_id = decode_message(writer.frames[0]).id
        reader.feed_data(encode_message(JsonRpcResponse(id=request_id, result=big)))
        assert await asyncio.wait_for(call, timeout=5) == big
    finally:
        reader.feed_eof()
        await client.close()

    reader = asyncio.StreamReader()
    writer = _CapturingWriter()
    service = IsolatedFeatureService(name="frames", version="1.0.0")
    serving = asyncio.create_task(service.serve(reader, writer))
    try:
        reader.feed_data(
            encode_message(JsonRpcRequest(method="health", params={"t": big}, id=9))
        )
        await _wait_for_frames(writer, 1)
        reply = decode_message(writer.frames[0])
        assert reply.id == 9
        assert reply.error is None
    finally:
        reader.feed_eof()
        await asyncio.wait_for(serving, timeout=5)


@pytest.mark.asyncio
async def test_unattributable_oversized_reply_ends_the_connection_instead_of_hanging():
    reader = asyncio.StreamReader(limit=MAX_FRAME_BYTES)
    writer = _CapturingWriter()
    client = IsolatedFeatureClient(reader, writer)
    try:
        call = asyncio.create_task(client.request("tools/call", {"n": 1}))
        await _wait_for_frames(writer, 1)
        # Valid JSON-RPC, but the id comes after the result, so it cannot be
        # read from the start of an oversized frame.
        reader.feed_data(
            b'{"jsonrpc":"2.0","result":"' + b"z" * MAX_FRAME_BYTES + b'","id":1}\n'
        )
        with pytest.raises(ProtocolError) as raised:
            await asyncio.wait_for(call, timeout=5)
        assert not isinstance(raised.value, FrameTooLargeError)
        assert client._closed_exc is not None
    finally:
        reader.feed_eof()
        await client.close()


@pytest.mark.asyncio
async def test_idless_frame_size_error_ends_the_connection_instead_of_hanging():
    reader = asyncio.StreamReader(limit=MAX_FRAME_BYTES)
    writer = _CapturingWriter()
    client = IsolatedFeatureClient(reader, writer)
    try:
        call = asyncio.create_task(client.request("tools/call", {"n": 1}))
        await _wait_for_frames(writer, 1)
        reader.feed_data(
            encode_message(
                JsonRpcResponse(
                    id=None,
                    error=JsonRpcError(code=FRAME_TOO_LARGE_ERROR_CODE, message="big"),
                )
            )
        )
        with pytest.raises(ProtocolError) as raised:
            await asyncio.wait_for(call, timeout=5)
        assert not isinstance(raised.value, FrameTooLargeError)
    finally:
        reader.feed_eof()
        await client.close()


@pytest.mark.asyncio
async def test_remote_frame_size_error_keeps_the_request_id():
    reader = asyncio.StreamReader(limit=MAX_FRAME_BYTES)
    writer = _CapturingWriter()
    client = IsolatedFeatureClient(reader, writer)
    try:
        call = asyncio.create_task(client.request("tools/call", {"n": 1}))
        await _wait_for_frames(writer, 1)
        request_id = decode_message(writer.frames[0]).id
        reader.feed_data(
            encode_message(
                JsonRpcResponse(
                    id=request_id,
                    error=JsonRpcError(code=FRAME_TOO_LARGE_ERROR_CODE, message="big"),
                )
            )
        )
        with pytest.raises(FrameTooLargeError) as raised:
            await asyncio.wait_for(call, timeout=5)
        assert raised.value.request_id == request_id
        assert raised.value.unsent is False
        assert client._closed_exc is None
    finally:
        reader.feed_eof()
        await client.close()


@pytest.mark.asyncio
async def test_config_transition_whose_reply_was_too_large_fences_the_client():
    """The child may have applied the transition; only its reply was lost."""
    from .test_isolated_feature import memory_stdio_pair

    host_reader, host_writer, service_reader, service_writer = memory_stdio_pair()
    transition_started = asyncio.Event()
    release_transition = asyncio.Event()

    class BlockingService(IsolatedFeatureService):
        def __init__(self) -> None:
            super().__init__(name="blocking", version="1.0.0")
            self.advertise_config_transition()

        async def on_config_transition(self, next_config):
            transition_started.set()
            await release_transition.wait()
            return ConfigTransitionResult.restart_required()

    service = BlockingService()
    service_task = asyncio.create_task(service.serve(service_reader, service_writer))
    client = IsolatedFeatureClient(host_reader, host_writer)
    try:
        await client.initialize(config={"token": "old"})
        transition = asyncio.create_task(
            client.prepare_config_transition({"token": "next"})
        )
        await asyncio.wait_for(transition_started.wait(), timeout=5)
        service_writer.write(
            encode_message(
                JsonRpcResponse(
                    id=client._next_id,
                    error=JsonRpcError(code=FRAME_TOO_LARGE_ERROR_CODE, message="big"),
                )
            )
        )
        with pytest.raises(ConfigTransitionError):
            await asyncio.wait_for(transition, timeout=5)
        assert client.replacement_required is True
    finally:
        release_transition.set()
        service_reader.close()
        await asyncio.gather(service_task, return_exceptions=True)
        await client.close()


def test_replacement_error_for_a_huge_request_id_stays_within_the_limit():
    huge_id = "i" * (MAX_FRAME_BYTES - 40)
    frame = IsolatedFeatureService._encode_frame(
        JsonRpcResponse(id=huge_id, result="x" * 100)
    )
    assert len(frame) <= MAX_FRAME_BYTES
    reply = decode_message(frame)
    assert reply.id is None
    assert reply.error is not None
    assert reply.error.code == FRAME_TOO_LARGE_ERROR_CODE


@pytest.mark.asyncio
async def test_config_transition_refused_before_sending_does_not_fence():
    """Nothing reached the child, so this is a plain rejection."""
    from .test_isolated_feature import memory_stdio_pair

    host_reader, host_writer, service_reader, service_writer = memory_stdio_pair()

    class TransitionService(IsolatedFeatureService):
        def __init__(self) -> None:
            super().__init__(name="transition", version="1.0.0")
            self.advertise_config_transition()

        async def on_config_transition(self, next_config):
            return ConfigTransitionResult.restart_required()

    service = TransitionService()
    service_task = asyncio.create_task(service.serve(service_reader, service_writer))
    client = IsolatedFeatureClient(host_reader, host_writer)
    try:
        await client.initialize(config={"token": "old"})
        with pytest.raises(ConfigTransitionError) as raised:
            await client.prepare_config_transition({"token": "z" * MAX_FRAME_BYTES})
        assert isinstance(raised.value.__cause__, FrameTooLargeError)
        assert raised.value.__cause__.unsent is True
        assert client.replacement_required is False
    finally:
        service_reader.close()
        await asyncio.gather(service_task, return_exceptions=True)
        await client.close()


@pytest.mark.asyncio
async def test_service_never_writes_an_oversized_response():
    """The service's own send path replaces the reply; the peer is not needed."""
    writer = _CapturingWriter()
    service = IsolatedFeatureService(name="frames", version="1.0.0")
    service._writer = writer

    await service._send(JsonRpcResponse(id=5, result="y" * MAX_FRAME_BYTES))

    assert len(writer.frames) == 1
    assert len(writer.frames[0]) <= MAX_FRAME_BYTES
    reply = decode_message(writer.frames[0])
    assert reply.id == 5
    assert reply.error is not None
    assert reply.error.code == FRAME_TOO_LARGE_ERROR_CODE
