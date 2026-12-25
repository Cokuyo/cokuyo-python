"""What happened in the plant."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypeAlias, TypedDict

from cokuyo._errors import InvalidError
from cokuyo._history import Moment, _Parts, moment

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from cokuyo._values import Data

EventCategory: TypeAlias = Literal[
    "alarm", "system", "action", "configuration", "access"
]
"""What an event is about. ``"action"``, ``"configuration"`` and ``"access"`` are the
audit trail, which needs the permission ``Audit``."""

EventJournal: TypeAlias = Literal["operation", "audit"]
"""The journal that keeps an event."""

AlarmPriority: TypeAlias = Literal["low", "medium", "high", "critical"]
"""How urgent an alarm is."""


class EventFilter(TypedDict, total=False):
    """Which events a search gives. Without any of these, all that may be read."""

    start: Moment
    """Only from this moment on."""
    end: Moment
    """Only before this moment."""
    time_zone: str
    """The one of the moments that do not say theirs, such as ``"America/Bogota"``. It
    is that of the plant unless it is given."""
    categories: Iterable[EventCategory]
    """Only of these categories."""
    kinds: Iterable[str]
    """Only of these kinds, such as ``"write"`` or ``"login"``."""
    path: str
    """Only about a variable, or about a folder and everything in it."""
    min_priority: AlarmPriority
    """Only alarms with this priority or a higher one."""
    account: int
    """Only what the account with this id did."""
    integration: int
    """Only what the integration with this id did."""


def native_filter(  # noqa: PLR0913
    *,
    start: Moment | None = None,
    end: Moment | None = None,
    time_zone: str | None = None,
    categories: Iterable[EventCategory] = (),
    kinds: Iterable[str] = (),
    path: str | None = None,
    min_priority: AlarmPriority | None = None,
    account: int | None = None,
    integration: int | None = None,
) -> dict[str, Any]:
    """Give a filter as the part in Rust takes it."""
    # A text is also an iterable, of its letters.
    if isinstance(categories, str) or isinstance(kinds, str):
        message = 'categories and kinds are lists, such as ["write"]'
        raise InvalidError(message)
    return {
        "start": None if start is None else moment(start),
        "end": None if end is None else moment(end),
        "time_zone": time_zone,
        "categories": list(categories),
        "kinds": list(kinds),
        "path": path,
        "min_priority": min_priority,
        "account": account,
        "integration": integration,
    }


@dataclass(frozen=True, slots=True)
class EventAuthor:
    """Who did something, and from where."""

    kind: str
    """Such as ``"user"``, ``"service_account"``, ``"integration"`` or ``"system"``."""
    id: int | None
    """The id of the account or of the integration."""
    name: str | None
    """The name of the account then, that of the integration now, or the user of the
    machine."""
    place: str
    """Such as ``"web"``, ``"cli"``, ``"sdk"`` or ``"screen"``."""
    address: str | None
    """The network address."""
    place_id: int | None
    """The id of the screen or of the plant gateway."""
    place_name: str | None
    """The name of the screen then."""


@dataclass(frozen=True, slots=True)
class EventObject:
    """Something that is not in the tree, such as an integration or a setting."""

    kind: str
    """Such as ``"integration"``, ``"conversion_profile"`` or ``"setting"``."""
    id: int | None
    """Its id. A setting has none."""
    name: str
    """Its name then, or the key of the setting."""


@dataclass(frozen=True, slots=True)
class Event:
    """Something that happened.

    A server may have categories and other names that are newer than the SDK: they are
    ``"unspecified"``.
    """

    category: str
    """An `EventCategory`."""
    kind: str
    """What happened, such as ``"alarm_active"``, ``"write"``, ``"variable_changed"``,
    ``"integration_failed"`` or ``"login"``."""
    time: datetime
    """When the server stored it, in UTC."""
    happened: datetime | None
    """When it happened, if that is not the same."""
    author: EventAuthor
    """Who did it, and from where."""
    path: str | None
    """The path that it is about, as it was then."""
    variable: int | None
    """The id of the variable."""
    folder: int | None
    """The id of the folder."""
    alarm: int | None
    """The id of the alarm."""
    priority: str | None
    """That of the alarm, which is an `AlarmPriority`."""
    message: str | None
    """What people read of the alarm."""
    object: EventObject | None
    """What it is about, when it is not in the tree."""
    before: Data | dict[str, Any] | list[Any] | None
    """What there was before: the value of a write, such as ``21.5``, or the variable
    or the settings that were changed."""
    after: Data | dict[str, Any] | list[Any] | None
    """What there is after it, in the same way."""
    details: Data | dict[str, Any] | list[Any] | None
    """The rest, which depends on ``kind``."""
    refused: str | None
    """Why it was refused, if it was, such as ``"PERMISSION_DENIED"``."""
    times: int
    """How many times the same was refused, when it is told only once."""
    failure: str | None
    """Why the device did not take a write."""
    seq: int
    """The seq of its batch, which says what came first."""
    journal: str
    """The `EventJournal` that keeps it."""
    number: int
    """Its place in the chain of its journal, from 1."""
    hash: str
    """Its hash there: SHA-256, in hexadecimal."""


@dataclass(frozen=True, slots=True)
class ChainProblem:
    """Something wrong in the chain of a journal."""

    kind: str
    """Such as ``"changed"`` or ``"missing"``."""
    first: int
    """The number of the first entry that has it."""
    last: int
    """The number of the last one."""
    message: str
    """An explanation in English, for people."""


@dataclass(frozen=True, slots=True)
class Verified:
    """What was found in the chain of a journal."""

    since: str
    """From which entry it was checked, in the form of ``last``. When it is not the
    one that was given, that one is no longer kept."""
    entries: int
    """How many entries were checked."""
    last: str
    """The last one that is good: its number, ``_`` and its hash. Whoever keeps it
    outside the server can give it to `Client.verify_events` another day."""
    last_time: datetime | None
    """When the server stored it. It is ``None`` when no entry was checked."""
    problem: ChainProblem | None
    """The first thing that is wrong, if there is any. Nothing after it was
    checked."""


class EventPages(_Parts[tuple[Event, ...]]):
    """Every event that matches, in pages. It comes from `Client.event_pages`.

    A page may have none and not be the last.
    """
