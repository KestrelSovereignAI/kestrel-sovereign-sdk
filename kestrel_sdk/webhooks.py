"""Send JSON webhooks and transfer bounded media over public, DNS-pinned HTTPS."""

import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from kestrel_sdk.resources import ResourceOutcomeUnknown
from kestrel_sdk.security.outbound import (
    SSRFError,
    assert_safe_url,
    pinned_httpx_async_transport,
)

_PRIVATE_HTTP = ContextVar("private-webhook-http", default=False)


class WebhookRequestError(ValueError):
    """The request could not be prepared safely and was not sent."""


class WebhookOutcomeUnknown(ResourceOutcomeUnknown):
    """The endpoint may have received the request. Reconcile before resending."""


@contextmanager
def _private_http_logging():
    """Refuse wire traces that can contain arbitrary peer headers or errors."""

    def allow_other_requests(_record: logging.LogRecord) -> bool:
        return not _PRIVATE_HTTP.get()

    # The pinned transport uses the direct HTTP/1.1 connection and never a proxy.
    loggers = [logging.getLogger(f"httpcore.{name}") for name in ("connection", "http11")]
    token = _PRIVATE_HTTP.set(True)
    for logger in loggers:
        logger.addFilter(allow_other_requests)
    try:
        yield
    finally:
        _PRIVATE_HTTP.reset(token)
        for logger in loggers:
            logger.removeFilter(allow_other_requests)


async def _bounded_body(response, limit: int) -> bytes:
    """Bound the wire bytes before decoding. Never surface response text on failure."""
    body = bytearray()
    if response.headers.get("content-encoding", "identity") != "identity":
        raise WebhookOutcomeUnknown("Unexpected webhook response encoding")
    async for chunk in response.aiter_raw():
        if len(chunk) + len(body) > limit:
            raise WebhookOutcomeUnknown("Webhook receipt too large")
        body.extend(chunk)
    return bytes(body)


async def _read_receipt(response, limit: int) -> dict:
    body = await _bounded_body(response, limit)
    try:
        value = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise WebhookOutcomeUnknown("Invalid webhook receipt")
    return value


async def post_webhook_json(
    url: str,
    payload: dict[str, Any],
    *,
    bearer_token: str | None = None,
    timeout_seconds: float = 15.0,
    max_payload_bytes: int = 256 * 1024,
    before_dispatch: Callable[[], None | Awaitable[None]] | None = None,
    on_accept: Callable[[dict], None] | None = None,
    max_receipt_bytes: int = 64 * 1024,
) -> int:
    """Make one POST and return its HTTP status after closing the response.

    Install the SDK's ``httpx`` extra to send. The URL, credentials, and response
    body are private. This function never follows a redirect or retries a POST.
    A 2xx response describes HTTP acceptance only. The caller owns the meaning
    of the status code and any downstream delivery confirmation.
    """
    if (
        not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
        or max_payload_bytes <= 0
        or max_receipt_bytes <= 0
    ):
        raise WebhookRequestError("Webhook time and payload limits must be positive and finite")
    if not isinstance(url, str) or "#" in url:
        raise WebhookRequestError("Webhook URL must be an HTTPS URL without a fragment")
    if not isinstance(payload, dict):
        raise WebhookRequestError("Webhook payload must be a JSON object")
    try:
        body = json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        body = None
    if body is None:
        raise WebhookRequestError("Webhook payload must be a valid UTF-8 JSON object")
    if len(body) > max_payload_bytes:
        raise WebhookRequestError("Webhook payload exceeds the configured byte limit")

    return await _exchange(
        "POST",
        url,
        body,
        "application/json",
        bearer_token,
        timeout_seconds,
        max_receipt_bytes,
        before_dispatch,
        on_accept,
        None,
    )


async def transfer_private_media(
    url: str,
    *,
    bearer_token: str,
    max_bytes: int,
    timeout_seconds: float = 15,
    upload: tuple[str, str, bytes] | None = None,
    fields: dict[str, str] | None = None,
    max_receipt_bytes: int = 64 * 1024,
) -> bytes:
    """Bounded authenticated HTTPS GET or one multipart POST. No redirects or retries.

    Callers must restrict credential destinations to their provider. For uploads
    supply a field name, MIME type and private content. Never send a local filename.
    """
    if (
        not bearer_token
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
        or min(max_bytes, max_receipt_bytes) <= 0
        or not isinstance(url, str)
        or "#" in url
    ):
        raise WebhookRequestError("Invalid media transfer settings")
    body, content_type = b"", None
    if upload is not None:
        body, content_type = await _multipart(upload, fields, max_bytes)
    result: list[bytes] = []
    status = await _exchange(
        "POST" if upload else "GET",
        url,
        body,
        content_type,
        bearer_token,
        timeout_seconds,
        max_receipt_bytes if upload else max_bytes,
        None,
        None,
        result.append,
    )
    if not result:
        raise WebhookOutcomeUnknown(f"Media endpoint returned status {status}")
    return result[0]


async def _multipart(
    upload: tuple[str, str, bytes], fields: dict[str, str] | None, limit: int
) -> tuple[bytes, str]:
    import httpx

    key, mime, data = upload
    if (
        not isinstance(data, bytes)
        or not data
        or len(data) > limit
        or not key
        or not mime
        or not mime.isascii()
        or not mime.isprintable()
        or any(not name.isidentifier() for name in [key, *(fields or {})])
        or key in (fields or {})
        or sum(len(k) + len(v) for k, v in (fields or {}).items()) > 4096
    ):
        raise WebhookRequestError("Invalid media upload")
    form = httpx.Request("POST", "/", data=fields, files={key: ("media", data, mime)})
    return await form.aread(), form.headers["content-type"]


async def _exchange(
    method: str,
    url: str,
    body: bytes,
    content_type: str | None,
    bearer_token: str | None,
    timeout_seconds: float,
    max_receipt_bytes: int,
    before_dispatch: Callable[[], None | Awaitable[None]] | None,
    on_accept: Callable[[dict], None] | None,
    on_bytes: Callable[[bytes], None] | None,
) -> int:
    import httpx

    headers = {"Content-Type": content_type} if content_type else {}
    if bearer_token is not None:
        if not bearer_token or any(not 33 <= ord(char) <= 126 for char in bearer_token):
            raise WebhookRequestError("Webhook bearer credential is invalid")
        headers["Authorization"] = f"Bearer {bearer_token}"

    dispatched = False
    try:
        async with asyncio.timeout(timeout_seconds):
            try:
                destination = await assert_safe_url(url, allowed_schemes=("https",))
                request = httpx.Request(method, destination.url, content=body, headers=headers)
            except (SSRFError, httpx.InvalidURL):
                request = None
            if request is None:
                raise WebhookRequestError("Webhook destination failed HTTPS validation")

            # Use the transport directly. The HTTPX client logs request URLs,
            # which can contain the authentication signature in their query.
            with _private_http_logging():
                async with pinned_httpx_async_transport(destination) as transport:
                    if before_dispatch is not None:
                        gate = before_dispatch()
                        if gate is not None:
                            await gate
                    dispatched = True
                    response = await transport.handle_async_request(request)
                    try:
                        if on_accept is not None and response.is_success:
                            on_accept(await _read_receipt(response, max_receipt_bytes))
                        if on_bytes is not None and response.is_success:
                            on_bytes(await _bounded_body(response, max_receipt_bytes))
                        return response.status_code
                    finally:
                        await response.aclose()
    except TimeoutError:
        if not dispatched:
            failure = WebhookRequestError("Webhook destination validation timed out before dispatch")
        else:
            failure = WebhookOutcomeUnknown("Webhook request timed out after dispatch began")
    except (httpx.ConnectError, httpx.ConnectTimeout):
        failure = WebhookRequestError("Webhook could not establish an HTTPS connection")
    except (httpx.TransportError, SSRFError):
        if not dispatched:
            failure = WebhookRequestError("Webhook transport could not prepare the request")
        else:
            failure = WebhookOutcomeUnknown("Webhook response could not be confirmed")
    raise failure
