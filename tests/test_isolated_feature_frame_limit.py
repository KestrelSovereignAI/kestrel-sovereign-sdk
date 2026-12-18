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
    HOST_INGRESS,
    MAX_FRAME_BYTES,
    MAX_HOST_INGRESS_NAME_BYTES,
    MAX_HOST_INGRESS_PAYLOAD_BYTES,
    FrameTooLargeError,
    IsolatedFeatureClient,
    IsolatedFeatureService,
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
        while len(writer.frames) < 2:
            await asyncio.sleep(0)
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
        while len(writer.frames) < 2:
            await asyncio.wait_for(asyncio.sleep(0.01), timeout=5)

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
