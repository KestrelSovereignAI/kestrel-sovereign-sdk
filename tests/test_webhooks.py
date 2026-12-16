import asyncio
import logging

import httpcore
import pytest

from kestrel_sdk.webhooks import (
    WebhookOutcomeUnknown,
    WebhookRequestError,
    post_webhook_json,
)


class RecordedHTTPStream(httpcore.AsyncNetworkStream):
    """Supply wire bytes below the native TLS/HTTP transport boundary."""

    def __init__(self, response):
        self.response = response
        self.writes = []
        self.server_hostname = None
        self.closed = False

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.server_hostname = server_hostname
        return self

    async def write(self, buffer, timeout=None):
        self.writes.append(buffer)

    async def read(self, max_bytes, timeout=None):
        response, self.response = self.response, b""
        if isinstance(response, Exception):
            raise response
        return response

    async def aclose(self):
        self.closed = True


@pytest.fixture
def wire(monkeypatch):
    address = "93.184.216.34"
    calls = []

    def resolve(host, port, **kwargs):
        assert host == "workflow.example"
        return [(None, None, None, None, (address, port))]

    def attach(response, *, connect_error=None):
        stream = RecordedHTTPStream(response)

        async def connect(self, host, port, **kwargs):
            calls.append((host, port))
            assert (host, port) == (address, 443)
            if connect_error is not None:
                raise connect_error
            return stream

        monkeypatch.setattr("socket.getaddrinfo", resolve)
        monkeypatch.setattr("httpcore._backends.anyio.AnyIOBackend.connect_tcp", connect)
        return stream, calls

    return attach


@pytest.mark.asyncio
@pytest.mark.parametrize("bearer", [None, "private-bearer-credential"])
async def test_post_preserves_the_signed_target_and_retires_without_reading_body(wire, caplog, bearer):
    caplog.set_level(logging.DEBUG)
    stream, calls = wire(
        b"HTTP/1.1 202 Accepted\r\nContent-Length: 9999\r\n"
        b"X-Reflected: private-signature private-bearer-credential\r\n\r\n"
    )
    status = await post_webhook_json(
        "https://workflow.example/hook?api-version=1&sig=a%2Bb%2Fprivate-signature",
        {"text": "hello"},
        bearer_token=bearer,
    )
    request = b"".join(stream.writes)
    assert status == 202
    assert calls == [("93.184.216.34", 443)]
    assert stream.server_hostname == "workflow.example"
    assert stream.closed
    assert request.startswith(b"POST /hook?api-version=1&sig=a%2Bb%2Fprivate-signature HTTP/1.1\r\n")
    assert b"\r\nHost: workflow.example\r\n" in request
    assert request.endswith(b'{"text":"hello"}')
    if bearer:
        assert b"\r\nAuthorization: Bearer private-bearer-credential\r\n" in request
    else:
        assert b"Authorization:" not in request
    assert "private-signature" not in caplog.text
    assert "private-bearer-credential" not in caplog.text


@pytest.mark.asyncio
async def test_redirect_is_never_followed(wire):
    stream, calls = wire(
        b"HTTP/1.1 307 Temporary Redirect\r\nLocation: https://other.example/hook\r\nContent-Length: 0\r\n\r\n"
    )
    assert await post_webhook_json("https://workflow.example/hook", {}) == 307
    assert len(calls) == 1
    assert stream.closed


@pytest.mark.asyncio
async def test_read_failure_is_unknown_and_not_retried(wire, caplog):
    caplog.set_level(logging.DEBUG)
    stream, calls = wire(httpcore.ReadError("credentials from peer diagnostics"))
    with pytest.raises(WebhookOutcomeUnknown, match="could not be confirmed") as failed:
        await post_webhook_json("https://workflow.example/hook", {})
    assert "credentials" not in str(failed.value)
    assert failed.value.__context__ is None
    assert len(calls) == 1
    assert stream.closed
    assert "credentials from peer diagnostics" not in caplog.text
    logging.getLogger("httpcore.http11").debug("unrelated trace after the webhook")
    assert "unrelated trace after the webhook" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [httpcore.ConnectError, httpcore.ConnectTimeout])
async def test_connection_failure_is_reported_as_not_sent(wire, error):
    stream, calls = wire(b"", connect_error=error("connect diagnostic"))
    with pytest.raises(WebhookRequestError, match="could not establish an HTTPS connection"):
        await post_webhook_json("https://workflow.example/hook", {})
    assert len(calls) == 1
    assert not stream.writes


@pytest.mark.asyncio
async def test_cancelled_request_closes_the_original_connection(wire):
    stream, calls = wire(b"")
    waiting = asyncio.Event()

    async def wait_for_response(max_bytes, timeout=None):
        waiting.set()
        await asyncio.Future()

    stream.read = wait_for_response
    operation = asyncio.create_task(post_webhook_json("https://workflow.example/hook", {}))
    async with asyncio.timeout(2):
        await waiting.wait()
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
    assert len(calls) == 1
    assert stream.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "payload", "kwargs", "error"),
    [
        ("http://workflow.example/hook", {}, {}, "HTTPS validation"),
        ("https://127.0.0.1/hook", {}, {}, "HTTPS validation"),
        ("https://workflow.example/hook#secret", {}, {}, "fragment"),
        ("https://workflow.example/hook", {"a": float("nan")}, {}, "UTF-8 JSON"),
        ("https://workflow.example/hook", {"a": "€"}, {"max_payload_bytes": 10}, "byte limit"),
        ("https://workflow.example/hook", {}, {"bearer_token": "bad\nvalue"}, "credential"),
    ],
)
async def test_invalid_input_fails_before_dispatch(wire, url, payload, kwargs, error):
    _, calls = wire(b"")
    with pytest.raises(WebhookRequestError, match=error):
        await post_webhook_json(url, payload, **kwargs)
    assert not calls


@pytest.mark.asyncio
async def test_dispatch_rechecks_the_original_owner_after_dns(wire):
    _, calls = wire(b"")

    def stopped():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await post_webhook_json("https://workflow.example/hook", {}, before_dispatch=stopped)
    assert not calls
