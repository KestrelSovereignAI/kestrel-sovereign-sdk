import pytest
from pydantic import ValidationError

from kestrel_sdk.channels.webhook import ChannelCallback, DeliveryUpdate, IncomingText
from kestrel_sdk.isolated_feature.protocol import ProtocolError


def test_callback_round_trip_keeps_direct_text_and_receipt_separate():
    message = IncomingText(message_id="same", peer="BR.private", timestamp=1, text="Olá, família!")
    update = DeliveryUpdate(message_id="same", timestamp=2, status="delivered")
    batch = ChannelCallback(account="private", events=[message, update])
    assert ChannelCallback.from_payload(batch.to_payload()) == batch
    assert "private" not in repr(batch) + repr(message)
    assert "família" not in repr(message)
    assert message.phone is None


@pytest.mark.parametrize(
    "extra",
    [
        {"tenant_id": "other"},
        {"agent_id": "other"},
        {"peer": ""},
        {"timestamp": True},
        {"message_id": "two\nlines"},
        {"text": ""},
        {"kind": "unknown"},
    ],
)
def test_invalid_or_owner_bearing_event_is_rejected_without_quoting_text(extra):
    message = {"kind": "text", "message_id": "id", "peer": "opaque", "timestamp": 1, "text": "private"}
    with pytest.raises(ValidationError) as exc:
        ChannelCallback.from_payload({"account": "hook", "events": [{**message, **extra}]})
    assert "private" not in str(exc.value)


def test_callback_enforces_the_existing_private_rpc_byte_limit():
    event = IncomingText(message_id="id", peer="peer", timestamp=1, text="ã" * 12000)
    with pytest.raises(ProtocolError, match="size limit"):
        ChannelCallback(account="hook", events=[event]).to_payload()


def test_private_reply_excludes_attachments_and_alternate_destinations():
    from kestrel_sdk.channels.webhook import (
        AcceptedReply,
        PrivateReply,
        UnsupportedMedia,
    )

    media = UnsupportedMedia(message_id="mid", peer="private", timestamp=1)
    reply = PrivateReply(account="sender", incoming=media, text="private")
    assert PrivateReply.model_validate_json(reply.model_dump_json()) == reply
    assert "private" not in repr(reply) + repr(AcceptedReply(message_id="private"))
    for extra in ({"to": "override"}, {"incoming": {**media.model_dump(), "url": "https://example.org"}}):
        with pytest.raises(ValidationError):
            PrivateReply.model_validate({**reply.model_dump(), **extra})


@pytest.mark.asyncio
async def test_bounded_webhook_receipt():
    import httpx

    from kestrel_sdk.webhooks import WebhookOutcomeUnknown, _read_receipt

    def response(body):
        return httpx.Response(200, stream=httpx.ByteStream(body))

    assert await _read_receipt(response(b'{"id":1}'), 8) == {"id": 1}
    for body in (b"[]", b"not-json", b"private text", b'{"id":10}'):
        with pytest.raises(WebhookOutcomeUnknown) as exc:
            await _read_receipt(response(body), 8)
        assert "private" not in str(exc.value)


def test_button_round_trip_separates_opaque_choices_from_authority():
    from kestrel_sdk.channels.webhook import (
        IncomingSelection,
        PrivateReply,
        ReplyButton,
    )

    event = IncomingText(message_id="one", peer="person", timestamp=1, text="ação")
    button = ReplyButton(choice_id="opaque", label="Permitir uma vez")
    reply = PrivateReply(account="host", incoming=event, text="Ação", buttons=[button])
    assert PrivateReply.model_validate_json(reply.model_dump_json()) == reply
    choice = IncomingSelection(
        message_id="two", peer="person", timestamp=3, in_reply_to="provider", choice_id=button.choice_id
    )
    batch = ChannelCallback(account="host", events=[choice])
    assert ChannelCallback.from_payload(batch.to_payload()) == batch
    assert "opaque" not in repr(button) + repr(choice) + repr(reply)
    for field in ("in_reply_to", "choice_id"):
        with pytest.raises(ValidationError):
            IncomingSelection.model_validate(choice.model_dump(exclude={field}))
    with pytest.raises(ValidationError):
        IncomingSelection.model_validate({**choice.model_dump(), "approved": True})
    for buttons in (
        [],
        [button, button],
        [button, ReplyButton(choice_id="other", label=" permitir uma vez ")],
    ):
        with pytest.raises(ValidationError):
            PrivateReply(account="host", incoming=event, text="Ação", buttons=buttons)


def test_voice_and_photo_contracts_are_private_and_scoped():
    from kestrel_sdk.channels.webhook import (
        IncomingVoice,
        PrivateImageQuestion,
        ReplyButton,
    )

    envelope = {"message_id": "private-id", "peer": "private-peer", "timestamp": 1}
    note = IncomingVoice(**envelope, media_id="private-media", in_reply_to="private-photo", sha256="a" * 64)
    batch = ChannelCallback(account="host", events=[note])
    assert ChannelCallback.from_payload(batch.to_payload()) == batch
    for invalid in ({"sha256": "wrong"}, {"in_reply_to": ""}, {"media_url": "https://example.org"}):
        with pytest.raises(ValidationError):
            IncomingVoice.model_validate(note.model_dump() | invalid)
    buttons = [ReplyButton(choice_id=choice, label=choice) for choice in ("yes", "no")]
    question = PrivateImageQuestion(
        account="host",
        incoming=IncomingText(**envelope, text="private-text"),
        text="private-question",
        image_id="private-upload",
        buttons=buttons,
    )
    assert "private-" not in repr(note) + repr(question)
    with pytest.raises(ValidationError):
        PrivateImageQuestion.model_validate(question.model_dump() | {"buttons": [buttons[0].model_dump()]})


@pytest.mark.asyncio
async def test_private_media_envelope_bounds_and_local_destination_denial():
    from email.parser import BytesParser
    from email.policy import default

    import httpx

    from kestrel_sdk.webhooks import (
        WebhookOutcomeUnknown,
        WebhookRequestError,
        _bounded_body,
        _multipart,
        transfer_private_media,
    )

    content = b"\xff\x00\nprivate"
    upload = ("file", "image/jpeg", content)
    wire, mime = await _multipart(upload, {"type": "image/jpeg"}, len(content))
    msg = BytesParser(policy=default).parsebytes(b"Content-Type: " + mime.encode() + b"\r\n\r\n" + wire)
    field, file = msg.iter_parts()
    assert field.get_content().strip() == "image/jpeg" and file.get_filename() == "media"
    assert file.get_payload(decode=True) == content
    for data in [
        ("file", "image/jpeg", b""),
        ("file", "invalid\rmime", content),
        ("file", "image/jpeg", content + b"!"),
    ]:
        with pytest.raises(WebhookRequestError):
            await _multipart(data, {}, len(content))
    for item in (None, upload):
        with pytest.raises(WebhookRequestError, match="HTTPS validation"):
            await transfer_private_media(
                "https://127.0.0.1/private", bearer_token="private", max_bytes=len(content), upload=item
            )
    for headers, limit in (({}, 1), ({"content-encoding": "gzip"}, 1000)):
        with pytest.raises(WebhookOutcomeUnknown):
            await _bounded_body(httpx.Response(200, headers=headers, stream=httpx.ByteStream(content)), limit)
    assert await _bounded_body(httpx.Response(200, stream=httpx.ByteStream(content)), len(content)) == content
