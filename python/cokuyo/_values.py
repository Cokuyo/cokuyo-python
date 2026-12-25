"""Values, and the news of what a program follows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import TYPE_CHECKING, Literal, TypeAlias

from cokuyo import _protocol as wire
from cokuyo._errors import InvalidError

if TYPE_CHECKING:
    from collections.abc import Callable

    from cokuyo._errors import Error, ServerError

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

Variable: TypeAlias = int | str
"""A variable, as a program names it: by its path, such as ``"/north/line1"``, or
by its id, which never changes."""

Data: TypeAlias = bool | int | float | str
"""The data of a value, of one of the four types of variable."""


class Quality(Enum):
    """Whether a value can be trusted."""

    GOOD = "good"
    """Current and trusted."""
    UNCERTAIN = "uncertain"
    """Usable with care."""
    BAD = "bad"
    """Not to be trusted."""


@dataclass(frozen=True, slots=True)
class Value:
    """A value of a variable."""

    data: Data
    """The data."""
    time: datetime
    """When it was produced, in UTC, as its device or whoever wrote it says. It
    never orders values."""
    quality: Quality
    """Whether it can be trusted."""
    reason: str | None
    """Why its quality is what it is, such as ``"COMMUNICATION_FAILURE"``, if the
    server knows."""

    @property
    def is_good(self) -> bool:
        """Whether its quality is good."""
        return self.quality is Quality.GOOD


@dataclass(frozen=True, slots=True)
class Reading:
    """What a variable has."""

    name: Variable
    """The variable, as the program named it."""
    id: int
    """Its id."""
    value: Value | None
    """``None`` when it has had no value yet."""


@dataclass(frozen=True, slots=True)
class Stored:
    """A write that is stored."""

    seq: int
    """The batch it is in."""
    write_id: int
    """Its number, which `Change.write_id` repeats."""


@dataclass(frozen=True, slots=True)
class Update:
    """What a variable has now, for `Client.follow`."""

    name: Variable
    """The variable, as the program named it."""
    id: int
    """Its id."""
    value: Value | None
    """``None`` when it has had no value yet."""
    is_current: bool
    """Whether it is kept up to date. It is not while there is no connection: then
    each variable is given once more, with what was known. When the connection is
    back, each one is given with what it has then."""


@dataclass(frozen=True, slots=True)
class Lost:
    """A variable is no longer followed."""

    name: Variable
    """The variable, as the program named it."""
    error: ServerError
    """Why, such as ``"NOT_FOUND"`` when it was removed. Another variable with the
    same path is a different one."""


@dataclass(frozen=True, slots=True)
class Start:
    """What each variable had at the beginning, for `Client.follow_every`.

    It is the first news, unless the program gave where to begin.
    """

    readings: tuple[Reading, ...]
    """One for each variable, in the order the program named them."""


@dataclass(frozen=True, slots=True)
class Change:
    """A change of a variable."""

    name: Variable
    """The variable, as the program named it."""
    id: int
    """Its id."""
    value: Value | None
    """``None`` when it is of a type that this version does not know."""
    write_id: int | None
    """The number of the write, when a person or a program wrote it. It is that of
    `Stored.write_id`."""
    is_late: bool
    """Whether it is an old value that arrives late, such as after an outage of a
    plant gateway. What the variable has now does not change."""


@dataclass(frozen=True, slots=True)
class Batch:
    """Changes that happened together."""

    seq: int
    """Its number. It only grows, but may skip some."""
    server_time: datetime
    """When the server closed it, in UTC."""
    changes: tuple[Change, ...]
    """The changes, in the order they happened."""


@dataclass(frozen=True, slots=True)
class Gap:
    """The server may no longer keep some changes.

    The program was away for too long, or is too slow. It goes on after them. What
    is missing is in the history.
    """

    through_seq: int
    """The last batch that may be missing."""


@dataclass(frozen=True, slots=True)
class Command:
    """A new value for the device, for `Driver.commands`.

    Answer it with `applied` or `failed`, so that whoever wrote it knows.
    """

    name: Variable
    """The variable, as the program named it."""
    id: int
    """Its id."""
    value: Value
    """The value."""
    _answer: Callable[[str | None], None] = field(repr=False, compare=False)

    def applied(self) -> None:
        """Say that the device took it.

        Raises:
            Error: When the server could not be told in 10 seconds.

        """
        self._answer(None)

    def failed(self, why: object) -> None:
        """Say that the device did not take it.

        Args:
            why: The reason, such as an exception, which whoever wrote it sees.

        Raises:
            Error: When the server could not be told in 10 seconds.

        """
        self._answer(str(why))


@dataclass(frozen=True, slots=True)
class Connection:
    """How the live connection of a client is."""

    state: Literal["idle", "connecting", "open", "lost"]
    """``"idle"`` when nothing needs it. When it is lost, the SDK keeps trying while
    something needs it."""
    error: Error | None
    """Why it is lost."""


News: TypeAlias = Update | Lost
"""What `Client.follow` gives."""

EveryNews: TypeAlias = Start | Batch | Gap | Lost
"""What `Client.follow_every` gives."""

CommandNews: TypeAlias = Command | Lost
"""What `Driver.commands` gives."""

_QUALITIES = {
    Quality.GOOD: wire.Quality.QUALITY_GOOD,
    Quality.UNCERTAIN: wire.Quality.QUALITY_UNCERTAIN,
    Quality.BAD: wire.Quality.QUALITY_BAD,
}

_GOOD = int(wire.Quality.QUALITY_GOOD)

_OF_QUALITIES = {int(number): quality for quality, number in _QUALITIES.items()}

_REASONS = {
    reason.name.removeprefix("REASON_"): int(reason) for reason in wire.Reason if reason
}

_OF_REASONS = {number: name for name, number in _REASONS.items()}

_FIRST = (datetime.min.replace(tzinfo=timezone.utc) - EPOCH) // timedelta(
    microseconds=1
)
_LAST = (datetime.max.replace(tzinfo=timezone.utc) - EPOCH) // timedelta(microseconds=1)


def read_time(micros: int) -> datetime:
    """Read a time of the protocol, or the nearest one that Python has."""
    return EPOCH + timedelta(microseconds=min(max(micros, _FIRST), _LAST))


def read_quality(quality: int, reason: int) -> tuple[Quality, str | None]:
    """Read a quality and its reason. One that is not known is never shown as good."""
    if quality == _GOOD:
        return Quality.GOOD, None
    return _OF_QUALITIES.get(quality, Quality.BAD), _OF_REASONS.get(reason)


def write_quality(quality: Quality, reason: str | None) -> tuple[int, int]:
    """Give a quality and its reason to the protocol."""
    if reason is None:
        return int(_QUALITIES[quality]), 0
    if quality is Quality.GOOD:
        message = "a good quality needs no reason"
        raise InvalidError(message)
    if reason not in _REASONS:
        message = f'there is no reason "{reason}"'
        raise InvalidError(message)
    return int(_QUALITIES[quality]), _REASONS[reason]


def read_data(data: wire.Data | None) -> Data | None:
    """Read the data of a value. ``None`` when this version does not know its type."""
    if data is None:
        return None
    if data.float_value is not None:
        return data.float_value
    if data.int_value is not None:
        return data.int_value
    return data.text_value if data.bool_value is None else data.bool_value


def read_value(value: wire.Value | None) -> Value | None:
    """Read a value. ``None`` when this version does not know the type of its data."""
    if value is None or (data := read_data(value.data)) is None:
        return None
    quality, reason = read_quality(value.quality, value.reason)
    return Value(data, read_time(value.source_time_us), quality, reason)
