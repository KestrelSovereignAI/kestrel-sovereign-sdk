"""Verified-sender carrier on ChannelMessage (kestrel-sovereign#4586 S1)."""

from __future__ import annotations

import copy
import dataclasses
import json
import pickle
from datetime import datetime, timezone

import pytest

from kestrel_sdk.channels import ChannelMessage, MessageDirection, VerifiedSender

FIELDS = ("scheme", "identity", "method", "evidence", "reference")
STRING_FIELDS = ("scheme", "identity", "method", "reference")
FIELD_LIMITS = {"scheme": 32, "identity": 512, "method": 64, "reference": 1024}


def _record(**overrides) -> dict:
    record = {
        "scheme": "telegram",
        "identity": "123456789",
        "method": "bot-api-update",
        "evidence": {"update_id": "987654", "chat_id": "123456789"},
        "reference": None,
    }
    record.update(overrides)
    return record


def _sender(**overrides) -> VerifiedSender:
    return VerifiedSender(**_record(**overrides))


def _message(**overrides) -> ChannelMessage:
    values = {
        "channel_type": "telegram",
        "direction": MessageDirection.INBOUND,
        "sender": "123456789",
        "recipient": "agent",
        "content": "hello",
        "id": "message-1",
        "timestamp": datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc),
        "metadata": {"thread": "abc"},
        "agent_id": "did:kestrel:test",
    }
    values.update(overrides)
    return ChannelMessage(**values)


# --- The type carries facts, never a verdict -------------------------------


def test_field_set_is_exactly_the_five_facts():
    assert tuple(field.name for field in dataclasses.fields(VerifiedSender)) == FIELDS
    sender = _sender()
    assert not hasattr(sender, "__dict__")
    assert tuple(sender.to_dict()) == FIELDS


def test_verified_sender_is_exported_from_channels():
    from kestrel_sdk import channels

    assert "VerifiedSender" in channels.__all__
    assert channels.VerifiedSender is VerifiedSender


def test_valid_construction_keeps_values_unchanged():
    sender = _sender(
        scheme="email",
        identity="alice@example.com",
        method="dkim",
        evidence={"dkim-domain": "example.com"},
        reference="<id-1@example.com>",
    )

    assert sender.scheme == "email"
    assert sender.identity == "alice@example.com"
    assert sender.method == "dkim"
    assert dict(sender.evidence) == {"dkim-domain": "example.com"}
    assert sender.reference == "<id-1@example.com>"


@pytest.mark.parametrize("field_name", STRING_FIELDS)
def test_values_at_their_bound_are_accepted(field_name):
    value = "a" * FIELD_LIMITS[field_name]

    assert getattr(_sender(**{field_name: value}), field_name) == value


def test_evidence_entries_at_their_bounds_are_accepted():
    evidence = {f"{index:064d}": "v" * 4096 for index in range(16)}

    assert dict(_sender(evidence=evidence).evidence) == evidence


# --- Construction refuses everything else with ValueError -------------------


@pytest.mark.parametrize("field_name", STRING_FIELDS)
@pytest.mark.parametrize(
    "bad_value",
    ["", " ", "line\nbreak", "nul\x00", "bell\x07", "bidi\u202eoverride", "tab\t"],
)
def test_empty_or_non_printable_strings_are_refused(field_name, bad_value):
    with pytest.raises(ValueError):
        _sender(**{field_name: bad_value})


@pytest.mark.parametrize("field_name", STRING_FIELDS)
def test_over_long_strings_are_refused(field_name):
    with pytest.raises(ValueError):
        _sender(**{field_name: "a" * (FIELD_LIMITS[field_name] + 1)})


@pytest.mark.parametrize("field_name", STRING_FIELDS)
@pytest.mark.parametrize("bad_value", [" padded", "padded "])
def test_surrounding_whitespace_is_refused_not_normalized(field_name, bad_value):
    with pytest.raises(ValueError):
        _sender(**{field_name: bad_value})


class _Text(str):
    pass


@pytest.mark.parametrize("field_name", ("scheme", "identity", "method"))
@pytest.mark.parametrize("bad_value", [None, 7, b"telegram", _Text("telegram")])
def test_required_strings_of_another_type_are_refused(field_name, bad_value):
    with pytest.raises(ValueError):
        _sender(**{field_name: bad_value})


@pytest.mark.parametrize("bad_value", [7, b"ref", _Text("ref")])
def test_reference_of_another_type_is_refused(bad_value):
    with pytest.raises(ValueError):
        _sender(reference=bad_value)


@pytest.mark.parametrize("bad_scheme", ["Telegram", "TELEGRAM", "1telegram", "-x", "tele gram", "tële"])
def test_scheme_must_be_a_lowercase_token(bad_scheme):
    with pytest.raises(ValueError):
        _sender(scheme=bad_scheme)


@pytest.mark.parametrize(
    "bad_evidence",
    [
        None,
        "update_id=1",
        [("update_id", "1")],
        {},
        {"update_id": 1},
        {"update_id": None},
        {"update_id": b"1"},
        {"update_id": ""},
        {"update_id": "a\nb"},
        {"update_id": "v" * 4097},
        {1: "1"},
        {"": "1"},
        {"key\x00": "1"},
        {"k" * 65: "1"},
        {f"key-{index}": "v" for index in range(17)},
    ],
)
def test_malformed_evidence_is_refused(bad_evidence):
    with pytest.raises(ValueError):
        _sender(evidence=bad_evidence)


def test_errors_name_the_field_but_never_echo_the_value():
    secret = "private-proof-material\n"

    with pytest.raises(ValueError) as caught:
        _sender(evidence={"signature": secret})

    assert "evidence value" in str(caught.value)
    assert "private-proof-material" not in str(caught.value)


# --- Evidence is immutable ---------------------------------------------------


def test_evidence_cannot_be_mutated_through_the_callers_mapping():
    evidence = {"update_id": "987654"}
    sender = _sender(evidence=evidence)

    evidence["update_id"] = "forged"
    evidence["extra"] = "added"
    del evidence["update_id"]

    assert dict(sender.evidence) == {"update_id": "987654"}


def test_evidence_cannot_be_mutated_through_the_record():
    sender = _sender()

    with pytest.raises(TypeError):
        sender.evidence["update_id"] = "forged"  # type: ignore[index]
    with pytest.raises(TypeError):
        del sender.evidence["update_id"]  # type: ignore[attr-defined]
    with pytest.raises(dataclasses.FrozenInstanceError):
        sender.evidence = {"update_id": "forged"}  # type: ignore[misc]


def test_serialized_evidence_is_a_detached_copy():
    sender = _sender()

    serialized = sender.to_dict()
    serialized["evidence"]["update_id"] = "forged"

    assert sender.evidence["update_id"] == "987654"


def test_equal_records_hash_equal():
    assert _sender() == _sender()
    assert hash(_sender()) == hash(_sender())
    assert _sender() != _sender(identity="other")


def test_copies_and_pickles_rebuild_a_validated_immutable_record():
    sender = _sender(reference="<id-1@example.com>")

    for duplicate in (
        copy.copy(sender),
        copy.deepcopy(sender),
        pickle.loads(pickle.dumps(sender)),
    ):
        assert duplicate == sender
        with pytest.raises(TypeError):
            duplicate.evidence["update_id"] = "forged"  # type: ignore[index]

    message = _message(verified_sender=sender)
    assert copy.deepcopy(message) == message


# --- ChannelMessage carrier ---------------------------------------------------


def test_verified_sender_is_the_last_field_and_defaults_to_none():
    fields = dataclasses.fields(ChannelMessage)

    assert fields[-1].name == "verified_sender"
    assert fields[-1].default is None
    assert _message().verified_sender is None


def test_existing_constructions_and_serialization_are_unchanged():
    timestamp = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    positional = ChannelMessage(
        "telegram",
        MessageDirection.INBOUND,
        "123456789",
        "agent",
        "hello",
        "message-1",
        timestamp,
        {"thread": "abc"},
        "did:kestrel:test",
    )

    assert positional == _message()
    assert positional.to_dict() == {
        "id": "message-1",
        "channel_type": "telegram",
        "direction": "inbound",
        "sender": "123456789",
        "recipient": "agent",
        "content": "hello",
        "timestamp": "2026-12-19T12:00:00+00:00",
        "metadata": {"thread": "abc"},
        "agent_id": "did:kestrel:test",
        "verified_sender": None,
    }


def test_to_dict_emits_the_record_as_a_plain_dict():
    sender = _sender(reference="<id-1@example.com>")

    serialized = _message(verified_sender=sender).to_dict()

    assert serialized["verified_sender"] == sender.to_dict()
    assert type(serialized["verified_sender"]["evidence"]) is dict
    assert json.loads(json.dumps(serialized)) == serialized


@pytest.mark.parametrize("bad_value", [_record(), "telegram:123", object()])
def test_message_refuses_a_verified_sender_of_another_type(bad_value):
    with pytest.raises(TypeError):
        _message(verified_sender=bad_value)


# --- from_dict fails closed ---------------------------------------------------


@pytest.mark.parametrize(
    "carried",
    [
        _record(),
        _record(reference="<id-1@example.com>"),
        _record(identity=""),
        {"is_sovereign": True},
        "telegram:123",
    ],
)
def test_from_dict_strips_any_record_without_the_opt_in(carried):
    data = _message().to_dict()
    data["verified_sender"] = carried

    restored = ChannelMessage.from_dict(data)

    assert restored.verified_sender is None
    assert ChannelMessage.from_dict(data, accept_verified_sender_scheme=None).verified_sender is None


def test_from_dict_strips_a_constructed_record_without_the_opt_in():
    data = _message(verified_sender=_sender()).to_dict()
    data["verified_sender"] = _sender()

    assert ChannelMessage.from_dict(data).verified_sender is None


def test_from_dict_does_not_mutate_its_input():
    data = _message(verified_sender=_sender()).to_dict()
    snapshot = copy.deepcopy(data)

    ChannelMessage.from_dict(data)
    ChannelMessage.from_dict(data, accept_verified_sender_scheme="telegram")

    assert data == snapshot


@pytest.mark.parametrize("reference", [None, "<id-1@example.com>"])
def test_from_dict_with_the_opt_in_round_trips_exactly(reference):
    message = _message(verified_sender=_sender(reference=reference))
    wire = json.loads(json.dumps(message.to_dict()))

    restored = ChannelMessage.from_dict(wire, accept_verified_sender_scheme="telegram")

    assert restored.verified_sender == message.verified_sender
    assert isinstance(restored.verified_sender, VerifiedSender)
    assert restored.to_dict() == message.to_dict()
    assert restored == message


def test_from_dict_with_the_opt_in_accepts_a_constructed_record():
    data = _message().to_dict()
    data["verified_sender"] = _sender()

    restored = ChannelMessage.from_dict(data, accept_verified_sender_scheme="telegram")

    assert restored.verified_sender == _sender()


def test_from_dict_with_the_opt_in_and_no_record_gives_none():
    data = _message().to_dict()

    assert ChannelMessage.from_dict(data, accept_verified_sender_scheme="telegram").verified_sender is None
    del data["verified_sender"]
    assert ChannelMessage.from_dict(data, accept_verified_sender_scheme="telegram").verified_sender is None


def test_from_dict_with_the_opt_in_accepts_an_absent_reference():
    record = _record()
    del record["reference"]
    data = _message().to_dict()
    data["verified_sender"] = record

    restored = ChannelMessage.from_dict(data, accept_verified_sender_scheme="telegram")

    assert restored.verified_sender == _sender()


def _malformed_records() -> list:
    records: list = []
    for required in ("scheme", "identity", "method", "evidence"):
        missing = _record()
        del missing[required]
        records.append(missing)
    for field_name in STRING_FIELDS:
        records.append(_record(**{field_name: ""}))
        records.append(_record(**{field_name: "a\x00b"}))
        records.append(_record(**{field_name: "a\nb"}))
        records.append(
            _record(**{field_name: "a" * (FIELD_LIMITS[field_name] + 1)})
        )
    records.extend(
        [
            _record(evidence={"update_id": 987654}),
            _record(evidence={"update_id": None}),
            _record(evidence={"update_id": ["987654"]}),
            _record(evidence={"update_id": "v" * 4097}),
            _record(evidence={}),
            _record(evidence=["update_id", "987654"]),
            _record(scheme="Telegram"),
            _record(is_sovereign=True),
            _record(principal="did:kestrel:sovereign"),
            "telegram:123456789",
            ["telegram", "123456789"],
            42,
        ]
    )
    return records


@pytest.mark.parametrize("record", _malformed_records())
def test_from_dict_with_the_opt_in_raises_on_a_malformed_record(record):
    data = _message().to_dict()
    data["verified_sender"] = record

    with pytest.raises(ValueError):
        ChannelMessage.from_dict(data, accept_verified_sender_scheme="telegram")


@pytest.mark.parametrize("record", _malformed_records())
def test_verified_sender_from_dict_raises_on_a_malformed_record(record):
    with pytest.raises(ValueError):
        VerifiedSender.from_dict(record)


@pytest.mark.parametrize("opt_in", [True, 1, b"telegram", ["telegram"]])
def test_the_accepted_scheme_must_be_a_string(opt_in):
    data = _message().to_dict()

    with pytest.raises(TypeError):
        ChannelMessage.from_dict(data, accept_verified_sender_scheme=opt_in)


@pytest.mark.parametrize("opt_in", ["", "Telegram", " telegram", "telegram ", "1telegram"])
def test_the_accepted_scheme_must_be_a_scheme_token(opt_in):
    data = _message().to_dict()

    with pytest.raises(ValueError):
        ChannelMessage.from_dict(data, accept_verified_sender_scheme=opt_in)


def test_the_boolean_opt_in_is_gone():
    data = _message(verified_sender=_sender()).to_dict()

    with pytest.raises(TypeError):
        ChannelMessage.from_dict(data, accept_verified_sender=True)  # type: ignore[call-arg]


def test_the_opt_in_is_keyword_only():
    data = _message(verified_sender=_sender()).to_dict()

    with pytest.raises(TypeError):
        ChannelMessage.from_dict(data, "telegram")  # type: ignore[misc]


@pytest.mark.parametrize("carried", [_record(scheme="email"), _sender(scheme="did")])
def test_the_opt_in_refuses_a_record_of_another_scheme(carried):
    data = _message().to_dict()
    data["verified_sender"] = carried

    with pytest.raises(ValueError):
        ChannelMessage.from_dict(data, accept_verified_sender_scheme="telegram")


def test_the_opt_in_accepts_its_own_scheme_only():
    data = _message().to_dict()
    data["verified_sender"] = _record(scheme="email", identity="alice@example.com")

    restored = ChannelMessage.from_dict(data, accept_verified_sender_scheme="email")

    assert restored.verified_sender == _sender(scheme="email", identity="alice@example.com")


# --- The type cannot be extended -----------------------------------------------


def test_verified_sender_cannot_be_subclassed():
    with pytest.raises(TypeError):

        class WithVerdict(VerifiedSender):  # noqa: F841
            is_sovereign = True

    with pytest.raises(TypeError):
        type("WithVerdict", (VerifiedSender,), {"is_sovereign": True})


# --- dataclasses helpers work on records ---------------------------------------


def test_asdict_and_astuple_work_on_a_record_and_a_message():
    sender = _sender(reference="<id-1@example.com>")
    message = _message(verified_sender=sender)

    as_dict = dataclasses.asdict(sender)
    assert dict(as_dict["evidence"]) == dict(sender.evidence)
    assert {key: value for key, value in as_dict.items() if key != "evidence"} == {
        "scheme": "telegram",
        "identity": "123456789",
        "method": "bot-api-update",
        "reference": "<id-1@example.com>",
    }
    assert dataclasses.astuple(sender)[:3] == ("telegram", "123456789", "bot-api-update")
    message_dict = dataclasses.asdict(message)
    assert dict(message_dict["verified_sender"]["evidence"]) == dict(sender.evidence)
    assert dataclasses.astuple(message)[-1][0] == "telegram"


def test_evidence_view_has_no_writable_state():
    evidence = _sender().evidence

    with pytest.raises(AttributeError):
        evidence._entries = {"update_id": "forged"}  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        evidence.extra = "added"  # type: ignore[attr-defined]
    with pytest.raises(TypeError):
        evidence._entries["update_id"] = "forged"  # type: ignore[attr-defined]
    assert copy.deepcopy(evidence) == evidence
    assert evidence == {"update_id": "987654", "chat_id": "123456789"}


# --- Second-review hardening ---------------------------------------------------


def test_evidence_cannot_be_reinitialized():
    sender = _sender()
    members = {sender}

    sender.evidence.__init__({"chat_id": "attacker", "x": 1})  # type: ignore[misc]

    assert dict(sender.evidence) == {"update_id": "987654", "chat_id": "123456789"}
    assert sender in members


def _mixin_subclass():
    class Swallow:
        def __init_subclass__(cls, **kwargs):
            pass

    class WithVerdict(Swallow, VerifiedSender):
        __slots__ = ()
        is_sovereign = True

    return WithVerdict


def test_a_message_refuses_a_subclass_that_slipped_past_the_courtesy_guard():
    forged = _mixin_subclass()(**_record())
    assert isinstance(forged, VerifiedSender)

    with pytest.raises(TypeError):
        _message(verified_sender=forged)
    data = _message().to_dict()
    data["verified_sender"] = forged
    with pytest.raises(ValueError):
        ChannelMessage.from_dict(data, accept_verified_sender_scheme="telegram")


@pytest.mark.parametrize("bad_value", [_record(), "telegram:123", object()])
def test_a_message_refuses_a_later_assignment_of_another_type(bad_value):
    message = _message()

    with pytest.raises(TypeError):
        message.verified_sender = bad_value
    assert message.verified_sender is None


def test_a_message_refuses_a_later_assignment_of_a_subclass():
    message = _message(verified_sender=_sender())

    with pytest.raises(TypeError):
        message.verified_sender = _mixin_subclass()(**_record())
    assert message.verified_sender == _sender()


def test_a_message_accepts_a_later_assignment_of_a_record_or_none():
    message = _message()

    message.verified_sender = _sender()
    assert message.verified_sender == _sender()
    message.verified_sender = None
    assert message.verified_sender is None


def test_asdict_renders_evidence_as_a_plain_json_serializable_dict():
    sender = _sender()
    as_dict = dataclasses.asdict(_message(verified_sender=sender))

    evidence = as_dict["verified_sender"]["evidence"]
    assert type(evidence) is dict
    evidence["update_id"] = "forged"
    assert sender.evidence["update_id"] == "987654"
    as_dict["timestamp"] = as_dict["timestamp"].isoformat()
    as_dict["direction"] = as_dict["direction"].value
    assert json.loads(json.dumps(as_dict))["verified_sender"]["scheme"] == "telegram"


def test_evidence_alone_copies_and_pickles_to_an_equal_read_only_view():
    evidence = _sender().evidence

    for duplicate in (copy.copy(evidence), pickle.loads(pickle.dumps(evidence))):
        assert duplicate == evidence
        assert type(duplicate) is type(evidence)
        with pytest.raises(TypeError):
            duplicate["update_id"] = "forged"  # type: ignore[index]


def test_a_subclass_adding_a_field_keeps_its_positional_order():
    @dataclasses.dataclass
    class Threaded(ChannelMessage):
        thread_id: str = ""

    timestamp = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    message = Threaded(
        "telegram",
        MessageDirection.INBOUND,
        "123456789",
        "agent",
        "hello",
        "message-1",
        timestamp,
        {},
        "did:kestrel:test",
        "THREAD",
    )

    assert message.thread_id == "THREAD"
    assert message.verified_sender is None


def test_verified_sender_cannot_be_passed_positionally():
    timestamp = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)

    with pytest.raises(TypeError):
        ChannelMessage(
            "telegram",
            MessageDirection.INBOUND,
            "123456789",
            "agent",
            "hello",
            "message-1",
            timestamp,
            {},
            "did:kestrel:test",
            _sender(),
        )
