"""The alarms that need attention."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias, cast

from cokuyo import _protocol as wire
from cokuyo._events import AlarmPriority, EventAuthor, read_author, short
from cokuyo._values import Value, read_time, read_value

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime


@dataclass(frozen=True, slots=True)
class AlarmAcknowledgement:
    """Who acknowledged an activation."""

    by: EventAuthor
    """Who."""
    comment: str | None
    """What they wrote."""


@dataclass(frozen=True, slots=True)
class AlarmActivation:
    """One time that an alarm became active."""

    seq: int
    """Its number. It says which one somebody saw when they acknowledge it."""
    value: Value | None
    """The value that caused it, with its time."""
    is_over: bool
    """Whether it is over."""
    returned: Value | None
    """The value it returned to normal with."""
    acknowledged: AlarmAcknowledgement | None
    """Who has seen it. ``None`` when nobody has."""


@dataclass(frozen=True, slots=True)
class AlarmShelving:
    """An alarm that somebody hid for a while."""

    by: EventAuthor
    """Who."""
    until: datetime
    """When it comes back by itself, in UTC."""
    reason: str
    """Why."""


@dataclass(frozen=True, slots=True)
class AlarmOutOfService:
    """An alarm that somebody turned off."""

    by: EventAuthor
    """Who."""
    reason: str
    """Why."""


@dataclass(frozen=True, slots=True)
class ActiveAlarm:
    """An alarm that is not normal.

    It is active, or it returned to normal and nobody has acknowledged it, or it is
    shelved or out of service.
    """

    id: int
    """Its id, which never changes."""
    variable: int
    """The id of its variable."""
    path: str
    """The path of its variable."""
    priority: AlarmPriority
    """How soon somebody must act."""
    message: str
    """What operators read."""
    response: str | None
    """What the operator should do."""
    activation: AlarmActivation | None
    """The last time that it became active. ``None`` when it is here only because it is
    shelved or out of service."""
    shelved: AlarmShelving | None
    """Why it is hidden for a while."""
    out_of_service: AlarmOutOfService | None
    """Why it is turned off."""


@dataclass(frozen=True, slots=True)
class AlarmNews:
    """What `Client.follow_alarms` gives."""

    changed: tuple[ActiveAlarm, ...]
    """How each alarm that changed is now, the most urgent first. The first news have
    the whole list, also when it is empty."""
    gone: tuple[ActiveAlarm, ...]
    """Those that left the list, as they were: they are normal now, or somebody shelved
    them or took them out of service, or they are no longer in the folder."""
    is_current: bool
    """Whether the list is kept up to date. It is not while there is no connection,
    which is told once. When the connection is back, the news have what changed
    meanwhile."""


Alarm: TypeAlias = int | ActiveAlarm
"""An alarm, as a program names it: by its id, or as one of those that it follows."""

SeenAlarm: TypeAlias = ActiveAlarm | tuple[int, int]
"""An alarm as somebody saw it, to acknowledge it: one of those that are followed, or
its id and the ``seq`` of its activation."""


def ids(alarms: Alarm | Iterable[Alarm]) -> list[int]:
    """Give the ids of some alarms."""
    if isinstance(alarms, int | ActiveAlarm):
        alarms = [alarms]
    return [one.id if isinstance(one, ActiveAlarm) else one for one in alarms]


def seen(alarms: ActiveAlarm | Iterable[SeenAlarm]) -> list[tuple[int, int]]:
    """Give the id and the activation of some alarms."""
    if isinstance(alarms, ActiveAlarm):
        alarms = [alarms]
    return [_seen(one) if isinstance(one, ActiveAlarm) else one for one in alarms]


def _seen(alarm: ActiveAlarm) -> tuple[int, int]:
    return alarm.id, 0 if alarm.activation is None else alarm.activation.seq


def read_alarm(alarm: wire.ActiveAlarm) -> ActiveAlarm:
    """Read an alarm as the server sends it."""
    shelved, out = alarm.shelved, alarm.out_of_service
    return ActiveAlarm(
        id=alarm.alarm,
        variable=alarm.variable,
        path=alarm.path,
        priority=cast("AlarmPriority", short(wire.AlarmPriority, alarm.priority)),
        message=alarm.message,
        response=alarm.response or None,
        activation=_read_activation(alarm.activation),
        shelved=None
        if shelved is None
        else AlarmShelving(
            read_author(shelved.by), read_time(shelved.until_us), shelved.reason
        ),
        out_of_service=None
        if out is None
        else AlarmOutOfService(read_author(out.by), out.reason),
    )


def _read_activation(activation: wire.AlarmActivation | None) -> AlarmActivation | None:
    if activation is None:
        return None
    seen_by = activation.acknowledged
    return AlarmActivation(
        seq=activation.seq,
        value=read_value(activation.value),
        is_over=activation.returned is not None,
        returned=read_value(activation.returned),
        acknowledged=None
        if seen_by is None
        else AlarmAcknowledgement(read_author(seen_by.by), seen_by.comment or None),
    )
