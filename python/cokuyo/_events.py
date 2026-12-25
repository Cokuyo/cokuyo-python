"""What happened in the plant."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypeAlias, TypedDict

from cokuyo import _protocol as wire
from cokuyo._errors import InvalidError
from cokuyo._history import Moment, Parts, moment
from cokuyo._values import read_time

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime
    from enum import IntEnum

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


def search(  # noqa: PLR0913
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
) -> wire.ReadEventsRequest:
    """Ask for the events of a filter."""
    # A text is also an iterable, of its letters.
    if isinstance(categories, str) or isinstance(kinds, str):
        message = 'categories and kinds are lists, such as ["write"]'
        raise InvalidError(message)
    return wire.ReadEventsRequest(
        from_="" if start is None else moment(start),
        to="" if end is None else moment(end),
        time_zone=time_zone or "",
        categories=[
            named(wire.EventCategory, "category", category) for category in categories
        ],
        kinds=list(kinds),
        path=path or "",
        min_priority=0 if min_priority is None else priority_named(min_priority),
        account=account,
        integration=integration,
    )


def named(names: type[IntEnum], what: str, name: str) -> int:
    """Give the number of what a program names in lower case."""
    for one in names:
        if one and name == short(names, one):
            return int(one)
    message = f'there is no {what} "{name}"'
    raise InvalidError(message)


def priority_named(name: str) -> int:
    """Give the number of a priority."""
    return named(wire.AlarmPriority, "priority", name)


def short(names: type[IntEnum], number: int) -> str:
    """Give `EVENT_CATEGORY_ALARM` as `alarm`. The first one has the same beginning."""
    first = names(0).name
    try:
        name = names(number).name
    except ValueError:
        # It is of a newer server.
        name = first
    return name[len(first) - len("UNSPECIFIED") :].lower()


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


class EventPages(Parts[tuple[Event, ...]]):
    """Every event that matches, in pages. It comes from `Client.event_pages`.

    A page may have none and not be the last.
    """


def read_author(author: wire.EventAuthor | None) -> EventAuthor:
    """Read who did something."""
    author = author or wire.EventAuthor()
    return EventAuthor(
        kind=short(wire.EventAuthorKind, author.kind),
        id=author.id,
        name=author.name or None,
        place=short(wire.EventPlace, author.place),
        address=author.address or None,
        place_id=author.place_id,
        place_name=author.place_name or None,
    )


def read_event(event: wire.Event) -> Event:
    """Read an event as the server sends it."""
    about = event.object
    return Event(
        category=short(wire.EventCategory, event.category),
        kind=event.kind,
        time=read_time(event.time_us),
        happened=None if event.happened_us is None else read_time(event.happened_us),
        author=read_author(event.author),
        path=event.path or None,
        variable=event.variable,
        folder=event.folder,
        alarm=event.alarm,
        priority=short(wire.AlarmPriority, event.priority) if event.priority else None,
        message=event.message or None,
        object=None if about is None else EventObject(about.kind, about.id, about.name),
        before=_read_json(event.before),
        after=_read_json(event.after),
        details=_read_json(event.details),
        refused=None if event.refused is None else _read_code(event.refused),
        times=event.times,
        failure=event.failure or None,
        seq=event.seq,
        journal=short(wire.EventJournal, event.journal),
        number=event.number,
        hash=event.hash,
    )


def _read_json(text: str) -> Any:  # noqa: ANN401
    return json.loads(text) if text else None


def _read_code(code: int) -> str:
    try:
        return wire.ErrorCode(code).name
    except ValueError:
        return wire.ErrorCode.UNSPECIFIED.name


def read_problem(problem: wire.EventChainProblem) -> ChainProblem:
    """Read what is wrong in a chain."""
    return ChainProblem(
        kind=short(wire.EventChainProblemKind, problem.kind),
        first=problem.first,
        last=problem.last,
        message=problem.message,
    )
