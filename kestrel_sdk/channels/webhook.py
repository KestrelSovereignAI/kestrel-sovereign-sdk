"""Private, pre-routing channel callbacks. Only the host can select an owner."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from kestrel_sdk.isolated_feature.protocol import validate_host_ingress_payload

CHANNEL_WEBHOOK = "channel-webhook-v1"
CHANNEL_PREPARE = "channel-prepare-v1"
CHANNEL_ACCEPTED = "channel-accepted-v1"
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=512, pattern=r"^[^\s\p{C}]+$")]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


class _DirectMessage(_Record):
    message_id: Identifier = Field(repr=False)
    peer: Identifier = Field(repr=False)
    phone: Identifier | None = Field(default=None, repr=False)
    timestamp: int = Field(gt=0)


class IncomingText(_DirectMessage):
    kind: Literal["text"] = "text"
    text: str = Field(min_length=1, max_length=16384, repr=False)


class IncomingSelection(_DirectMessage):
    """A provider button event. The host must verify the original sent message and choice."""

    kind: Literal["selection"] = "selection"
    in_reply_to: Identifier = Field(repr=False)
    choice_id: Identifier = Field(repr=False)


class IncomingVoice(_DirectMessage):
    """Opt-in quoted voice note. The private host authorizes retrieval, never the agent."""

    kind: Literal["voice"] = "voice"
    in_reply_to: Identifier = Field(repr=False)
    media_id: Identifier = Field(repr=False)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$", repr=False)


class ReplyButton(_Record):
    """The host owns the opaque choice, never infer a decision from the label."""

    choice_id: Identifier = Field(repr=False)
    label: str = Field(min_length=1, max_length=64, repr=False)


class UnsupportedMedia(_DirectMessage):
    """The direct envelope only. No attachment reference, caption or bytes."""

    kind: Literal["media"] = "media"


class PrivateReply(_Record):
    """Host-selected destination, never an agent tool argument."""

    account: Identifier = Field(repr=False)
    incoming: Annotated[IncomingText | UnsupportedMedia, Field(discriminator="kind")] = Field(repr=False)
    text: str = Field(min_length=1, max_length=16384, repr=False)

    buttons: list[ReplyButton] | None = Field(default=None, min_length=1, max_length=3, repr=False)

    @model_validator(mode="after")
    def distinct_choices(self):
        if self.buttons and (
            not isinstance(self.incoming, IncomingText)
            or len({b.choice_id for b in self.buttons}) != len(self.buttons)
            or len({b.label.strip().casefold() for b in self.buttons if b.label.strip()}) != len(self.buttons)
        ):
            raise ValueError("Distinct choices on a direct text turn required")
        return self


class PrivateImageQuestion(PrivateReply):
    """One uploaded image and an explicit choice, in response to a direct request."""

    incoming: IncomingText = Field(repr=False)
    image_id: Identifier = Field(repr=False)
    buttons: list[ReplyButton] = Field(min_length=2, max_length=3, repr=False)


class AcceptedReply(_Record):
    """Provider acceptance. Delivery still requires a separate receipt."""

    message_id: Identifier = Field(repr=False)


class DeliveryUpdate(_Record):
    """Provider evidence for an existing send. Never a new chat turn."""

    kind: Literal["delivery"] = "delivery"
    message_id: Identifier = Field(repr=False)
    status: Identifier
    timestamp: int = Field(gt=0)


class ChannelCallback(_Record):
    """One authenticated provider batch, before any tenant lookup."""

    account: Identifier = Field(repr=False)
    events: list[
        Annotated[
            IncomingText | IncomingSelection | IncomingVoice | UnsupportedMedia | DeliveryUpdate,
            Field(discriminator="kind"),
        ]
    ] = Field(max_length=256, repr=False)

    def to_payload(self) -> dict:
        payload = self.model_dump(mode="json")
        validate_host_ingress_payload(payload)
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> "ChannelCallback":
        validate_host_ingress_payload(payload)
        return cls.model_validate(payload)
