"""What is sent and read, against the library of Protocol Buffers."""

import random
from enum import IntEnum

import pytest
from cokuyo.v1 import (  # noqa: F401
    auth_service_pb2,
    events_service_pb2,
    history_service_pb2,
    live_pb2,
)
from google.protobuf import descriptor, descriptor_pool, message_factory

from cokuyo import _protocol as wire
from cokuyo._publisher import readings
from cokuyo._wire import DecodeError, Message, varint

MESSAGES = [
    one for one in vars(wire).values() if isinstance(one, type) and one is not Message
]
MESSAGES = [one for one in MESSAGES if issubclass(one, Message)]
SENT = [one for one in MESSAGES if "encode" in vars(one)]
RECEIVED = [one for one in MESSAGES if "read" in vars(one)]

NUMBERS = {
    "int32": [1, -1, 2**31 - 1, -(2**31)],
    "int64": [1, -1, 300, 2**63 - 1, -(2**63)],
    "uint32": [1, 127, 128, 2**32 - 1],
    "uint64": [1, 127, 128, 2**63, 2**64 - 1],
    "sint64": [1, -1, 2**63 - 1, -(2**63)],
    "fixed64": [1, 2**64 - 1],
    "double": [0.5, -1e300, float("inf")],
    "bool": [True],
    "string": ["a", "/planta/señal", "x" * 200],
    "bytes": [b"\0", b"\xff" * 130],
}


@pytest.fixture
def original():
    """Give the class that the library has for a message."""
    pool = descriptor_pool.Default()
    names = {
        value: name.removeprefix("TYPE_").lower()
        for name, value in vars(descriptor.FieldDescriptor).items()
        if name.startswith("TYPE_")
    }

    def give(name):
        found = pool.FindMessageTypeByName(f"cokuyo.v1.{name}")
        return message_factory.GetMessageClass(found), names

    return give


def fill(message, names, chance, depth=0):
    """Put something in most of the fields."""
    for field in message.DESCRIPTOR.fields:
        if chance.random() < 0.3 or depth > 5:
            continue
        kind = names[field.type]
        count = chance.randint(1, 3) if field.is_repeated else 1
        for _ in range(count):
            if kind == "message":
                there = getattr(message, field.name)
                inside = there.add() if field.is_repeated else there
                inside.SetInParent()
                fill(inside, names, chance, depth + 1)
                continue
            choices = NUMBERS.get(kind)
            if kind == "enum":
                choices = [one.number for one in field.enum_type.values if one.number]
            value = chance.choice(choices)
            if field.is_repeated:
                getattr(message, field.name).append(value)
            else:
                setattr(message, field.name, value)


def own(kind, message):
    """Give the message of the SDK that is the same, and forget what it lacks."""
    given = {}
    here = {name.removesuffix("_"): name for name in kind.__slots__}
    for field in message.DESCRIPTOR.fields:
        if field.name not in here:
            message.ClearField(field.name)
            continue
        value = getattr(message, field.name)
        if field.message_type is not None:
            inside = getattr(wire, field.message_type.name)
            if field.is_repeated:
                value = [own(inside, one) for one in value]
            else:
                there = message.HasField(field.name)
                value = own(inside, value) if there else None
        elif field.is_repeated:
            value = list(value)
        elif field.has_presence and not message.HasField(field.name):
            value = None
        given[here[field.name]] = value
    return kind(**given)


def shown(message):
    """Give what a message of the SDK has, to compare it."""
    if isinstance(message, Message):
        fields = {name: shown(getattr(message, name)) for name in message.__slots__}
        return type(message).__name__, fields
    return [shown(one) for one in message] if isinstance(message, list) else message


@pytest.mark.parametrize("kind", SENT, ids=lambda kind: kind.__name__)
def test_what_is_sent_is_understood(original, kind):
    chance = random.Random(kind.__name__)
    for _ in range(20):
        there, names = original(kind.__name__)
        message = there()
        fill(message, names, chance)
        sent = own(kind, message).encode()
        assert there.FromString(sent) == message


@pytest.mark.parametrize("kind", RECEIVED, ids=lambda kind: kind.__name__)
def test_what_arrives_is_read(original, kind):
    chance = random.Random(kind.__name__)
    for _ in range(20):
        there, names = original(kind.__name__)
        message = there()
        fill(message, names, chance)
        # What the SDK does not know is still there.
        arrives = message.SerializeToString()
        assert shown(kind.decode(arrives)) == shown(own(kind, message))


def test_what_is_broken_is_never_another_error(original):
    chance = random.Random(1)
    there, names = original("ServerMessage")
    for _ in range(300):
        message = there()
        fill(message, names, chance)
        arrives = bytearray(message.SerializeToString())
        for _ in range(3):
            if arrives:
                arrives[chance.randrange(len(arrives))] = chance.randrange(256)
        for some in (arrives, arrives[: len(arrives) // 2]):
            try:
                wire.ServerMessage.decode(bytes(some))
            except DecodeError:  # noqa: PERF203
                continue


def test_the_enums_are_those_of_the_protocol(original):
    original("ServerMessage")
    enums = [one for one in vars(wire).values() if isinstance(one, type)]
    enums = [one for one in enums if issubclass(one, IntEnum) and one is not IntEnum]
    assert enums
    for enum in enums:
        there = descriptor_pool.Default().FindEnumTypeByName(
            f"cokuyo.v1.{enum.__name__}"
        )
        numbers = {one.name: one.number for one in there.values}
        assert {one.name: int(one) for one in enum} == numbers


def test_the_readings_of_a_driver(original):
    values = [1.5, 7, -7, True, False, "auto", "", 0, 0.0, None]
    there, _ = original("IntegrationReadings")
    for quality in [(1, 0), (3, 9)]:
        given = [(2**40 + n, value) for n, value in enumerate(values)]
        sent = b"".join(readings(given, 1_700_000_000_123_456, quality))
        message = there.FromString(sent)
        for (variable, value), reading in zip(given, message.readings, strict=True):
            assert reading.variable == variable
            if value is None:
                assert reading.WhichOneof("reading") == "quality"
                said = reading.quality
            else:
                said = reading.value
                data = getattr(said.data, said.data.WhichOneof("data"))
                assert (type(data), data) == (type(value), value)
            assert said.source_time_us == 1_700_000_000_123_456
            assert (said.quality, said.reason) == quality


def test_a_number_that_does_not_end_is_refused():
    assert varint(-1) == b"\xff" * 9 + b"\x01"
    with pytest.raises(DecodeError, match="does not end"):
        wire.ServerMessage.decode(b"\xff" * 20)
    assert repr(wire.LoginRequest(password="secret")) == "<LoginRequest>"
