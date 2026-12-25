"""The client of a server."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timedelta
from numbers import Integral, Real
from typing import TYPE_CHECKING, Generic, Literal, TypeVar, overload

from cokuyo import _protocol as wire
from cokuyo._alarms import (
    ActiveAlarm,
    Alarm,
    AlarmNews,
    SeenAlarm,
    ids,
    seen,
)
from cokuyo._auth import Login
from cokuyo._core import Core
from cokuyo._errors import ClosedError, InvalidError
from cokuyo._events import (
    AlarmPriority,
    Event,
    EventFilter,
    EventJournal,
    EventPages,
    Verified,
    named,
    priority_named,
    search,
)
from cokuyo._feed import seconds
from cokuyo._history import HistoryFile, HistoryValues, Moment, Past, moment
from cokuyo._values import (
    EPOCH,
    CommandNews,
    Connection,
    Data,
    EveryNews,
    News,
    Quality,
    Reading,
    Stored,
    Variable,
    write_quality,
)

if TYPE_CHECKING:
    from types import TracebackType

    from typing_extensions import Self, Unpack

    from cokuyo._alarm_list import AlarmList
    from cokuyo._every import Every
    from cokuyo._feed import Followed

N = TypeVar("N")

_LARGEST_ID = (1 << 64) - 1


@overload
def connect(
    address: str,
    *,
    token: str,
    authorities: str | bytes | None = None,
    key: str | None = None,
) -> Client: ...


@overload
def connect(
    address: str,
    *,
    email: str,
    password: str,
    authorities: str | bytes | None = None,
    key: str | None = None,
) -> Client: ...


def connect(  # noqa: PLR0913
    address: str,
    *,
    token: str | None = None,
    email: str | None = None,
    password: str | None = None,
    authorities: str | bytes | None = None,
    key: str | None = None,
) -> Client:
    """Log in at a server.

    Args:
        address: Such as ``"https://planta-norte"`` or ``"planta-norte:8443"``.
        token: The token of a service account, as programs use.
        email: The email of a person, with their password.
        password: The password of that person.
        authorities: Trusts the servers whose certificate one of these authorities
            signed, in PEM, instead of those that the operating system trusts.
        key: Trusts only the server whose key has this fingerprint, whatever its
            certificate says. ``cokuyo-server init`` shows it, and so does
            `UntrustedError`.

    Raises:
        Error: When the server cannot be reached, is not trusted or refuses the
            login.

    """
    is_person = email is not None and password is not None
    if (token is None) is not is_person or (email is None) is not (password is None):
        message = "give the token of a service account, or an email and its password"
        raise InvalidError(message)
    login = Login(token=token, email=email or "", password=password or "")
    return Client(Core(address, login, _trusted(authorities, key), key))


def connect_driver(
    address: str,
    *,
    token: str,
    authorities: str | bytes | None = None,
    key: str | None = None,
) -> Driver:
    """Connect the program of an External driver.

    Args:
        address: As in `connect`.
        token: The token that creating the External driver gave.
        authorities: As in `connect`.
        key: As in `connect`.

    Raises:
        Error: When the server cannot be reached, is not trusted or refuses the
            token. It is a `ServerError` with ``"UNAVAILABLE"`` while the driver is
            disabled.

    """
    login = Login(token=token, is_driver=True)
    return Driver(Core(address, login, _trusted(authorities, key), key))


def _trusted(authorities: str | bytes | None, key: str | None) -> bytes | None:
    """Give the authorities, unless the key is what says who the server is."""
    if authorities is not None and key is not None:
        message = "give the authorities to trust or the key, not both"
        raise InvalidError(message)
    return authorities.encode() if isinstance(authorities, str) else authorities


class _Connected:
    """What a client and a driver have in common."""

    def __init__(self, core: Core) -> None:
        self._core = core

    @overload
    def read(  # type: ignore[overload-overlap]
        self, variables: Variable, *, give_up_after: float | None = None
    ) -> Reading: ...

    @overload
    def read(
        self, variables: Iterable[Variable], *, give_up_after: float | None = None
    ) -> list[Reading]: ...

    def read(
        self,
        variables: Variable | Iterable[Variable],
        *,
        give_up_after: float | None = None,
    ) -> Reading | list[Reading]:
        """Read what a variable has now, or several, once.

        Args:
            variables: One variable, or several.
            give_up_after: How many seconds to insist while there is no connection:
                10 unless it is given.

        Returns:
            What the variable has, or a list in the order of the variables.

        Raises:
            VariablesError: When some of them cannot be read. It says which.
            Error: When none could be asked for.

        """
        readings = self._core.read(_names(variables), give_up_after)
        return readings[0] if isinstance(variables, int | str) else readings

    def follow(
        self,
        variables: Variable | Iterable[Variable],
        *,
        interval: float | None = None,
        give_up_after: float | None = None,
    ) -> Following:
        """Follow the last value of some variables, as screens need.

        It never falls behind: when a variable changes several times before the
        program takes it, only the last value is given.

        Args:
            variables: One variable, or several.
            interval: The shortest time between two values of a variable, in
                seconds: 0.1 unless it is given.
            give_up_after: How many seconds to insist on beginning, while there is
                no connection: 10 unless it is given.

        Raises:
            VariablesError: When some of them cannot be followed. It says which.
            Error: When it could not begin.

        """
        followed = self._core.follow(_names(variables), interval, give_up_after)
        return Following(self._core, followed)

    def follow_every(
        self,
        variables: Variable | Iterable[Variable],
        *,
        after: int | None = None,
        give_up_after: float | None = None,
    ) -> FollowingEvery:
        """Follow every change of some variables, as programs that count need.

        The changes are given in order and already stored. After losing the
        connection, it goes on where it was. A program that is slow for a while
        misses nothing either: the server keeps the changes.

        Args:
            variables: One variable, or several: 10,000 at most.
            after: Begins with the changes after this batch, instead of those from
                now on. It is what `FollowingEvery.last_seq` gave before the
                program was stopped.
            give_up_after: How many seconds to insist on beginning, while there is
                no connection: 10 unless it is given.

        Raises:
            VariablesError: When some of them cannot be followed. It says which.
            Error: When it could not begin.

        """
        followed = self._core.follow_every(_names(variables), after, give_up_after)
        return FollowingEvery(self._core, followed)

    def history(  # noqa: PLR0913
        self,
        variables: Variable | Iterable[Variable],
        start: Moment,
        end: Moment | None = None,
        *,
        every: str | None = None,
        points: int | None = None,
        time_zone: str | None = None,
    ) -> Past:
        """Give what some variables had in the past.

        It gives what a chart needs: each value of the variables that have few, and
        intervals of the others. With ``every``, it gives intervals of that length.

            past = plant.history("/north/pump1/speed", "2026-12-01", every="1d")
            for day in past.series[0].intervals:
                print(day.start, day.average, day.max)

        Args:
            variables: One variable, or several: 100 at most.
            start: The first moment, such as ``"2026-12-01"``, which is the start of
                that day at the plant.
            end: The moment after the last one. It is now unless it is given.
            every: How long each interval is: seconds, minutes or hours that divide a
                day exactly, such as ``"10s"``, ``"15m"`` or ``"6h"``, or one of
                ``"1d"``, ``"1w"``, ``"1mo"`` and ``"1y"``.
            points: How many points of each variable a chart can show, such as its
                width in pixels: 1,000 unless it is given, and 10,000 at most.
            time_zone: The one that says when each day starts, and of the moments
                that do not say theirs, such as ``"America/Bogota"``. It is that of
                the plant unless it is given.

        Raises:
            Error: When it could not be read. If one of the variables may not be
                viewed, none is given.

        """
        request = _past(variables, start, end, time_zone)
        request.interval = every or ""
        request.max_points = points or 0
        return self._core.history(request)

    def history_values(
        self,
        variables: Variable | Iterable[Variable],
        start: Moment,
        end: Moment | None = None,
        *,
        time_zone: str | None = None,
    ) -> HistoryValues:
        """Give every value that some variables had, in pages for a ``for``.

        They come by days of UTC, and in each day by variables, so those of one
        variable are always in order. The rest is as in `history`.
        """
        return self._core.history_values(_past(variables, start, end, time_zone))

    def download_history(  # noqa: PLR0913
        self,
        variables: Variable | Iterable[Variable],
        start: Moment,
        end: Moment | None = None,
        *,
        every: str | None = None,
        time_zone: str | None = None,
        format: Literal["csv", "parquet"] = "csv",  # noqa: A002
    ) -> HistoryFile:
        """Download every value of some variables as one file of any size.

            plant.download_history(
                "/north/pump1/speed", "2026-12-01", format="parquet"
            ).save("december.parquet")

        With ``every``, it has what each interval was like. It leaves an entry in the
        audit trail. The rest is as in `history`.

        Args:
            variables: One variable, or several: 100 at most.
            start: The first moment.
            end: The moment after the last one. It is now unless it is given.
            every: How long each interval is.
            time_zone: The one that says when each day starts.
            format: The kind of file.

        Raises:
            Error: When it did not begin.

        """
        past = _past(variables, start, end, time_zone)
        return self._core.download(
            wire.ExportHistoryRequest(
                ids=past.ids,
                paths=past.paths,
                from_=past.from_,
                to=past.to,
                interval=every or "",
                time_zone=past.time_zone,
                format=_file_format(format),
            )
        )

    def events(
        self,
        *,
        limit: int = 100,
        oldest_first: bool = False,
        **filter: Unpack[EventFilter],  # noqa: A002
    ) -> tuple[Event, ...]:
        """Search what happened in the plant, the newest first.

        It has alarms, the state of the server and its integrations, and the audit
        trail, which says who did what.

            for event in plant.events(kinds=["write"], path="/north"):
                print(event.time, event.author.name, event.path, event.after)

        Args:
            limit: How many events it gives at most.
            oldest_first: Gives the oldest first.
            filter: Which events: see `EventFilter`.

        Raises:
            Error: When they could not be read.

        """
        if limit < 1:
            message = "limit is how many events to give, from 1"
            raise InvalidError(message)
        return self._core.events(_in_order(search(**filter), oldest_first), limit)

    def event_pages(
        self,
        *,
        oldest_first: bool = False,
        **filter: Unpack[EventFilter],  # noqa: A002
    ) -> EventPages:
        """Give every event that matches, in pages for a ``for``.

        The rest is as in `events`.
        """
        return self._core.event_pages(_in_order(search(**filter), oldest_first))

    def download_events(
        self,
        *,
        format: Literal["csv", "parquet"] = "csv",  # noqa: A002
        **filter: Unpack[EventFilter],  # noqa: A002
    ) -> HistoryFile:
        """Download every event that matches as one file of any size, oldest first.

            plant.download_events(start="2026-12-01").save("december.csv")

        It leaves an entry in the audit trail.

        Args:
            format: The kind of file.
            filter: Which events: see `EventFilter`.

        Raises:
            Error: When it did not begin.

        """
        which = search(**filter)
        return self._core.download(
            wire.ExportEventsRequest(
                from_=which.from_,
                to=which.to,
                time_zone=which.time_zone,
                categories=which.categories,
                kinds=which.kinds,
                path=which.path,
                min_priority=which.min_priority,
                account=which.account,
                integration=which.integration,
                format=_file_format(format),
            )
        )

    def verify_events(
        self, journal: EventJournal = "audit", *, since: str | None = None
    ) -> Verified:
        """Check that nobody changed or took out an entry of a journal of events.

        Each entry has the hash of the one before, so a change breaks the chain.
        Whoever can write on the disk of the server could make the whole chain again:
        that is found only with a ``last`` that was kept somewhere else.

        Args:
            journal: The audit trail, or ``"operation"``.
            since: The ``last`` of another time.

        Raises:
            Error: When it could not be checked.

        """
        number = named(wire.EventJournal, "journal", journal)
        request = wire.VerifyEventsRequest(journal=number, after=since or "")
        return self._core.verify_events(request)

    @property
    def connection(self) -> Connection:
        """How the live connection is, which programs show or log.

        They do not need it to work.
        """
        return self._core.connection()

    def close(self) -> None:
        """Close the client, and all that it follows. The session does not end."""
        self._core.close()

    def __enter__(self) -> Self:
        """Give the client, which is closed at the end of the ``with``."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the client."""
        self.close()


class Client(_Connected):
    """An account at work in a server. It comes from `connect`.

    Several threads may use it at once, and they share one connection.
    """

    def write(
        self,
        variable: Variable,
        value: Data,
        *,
        time: datetime | None = None,
        give_up_after: float | None = None,
    ) -> Stored:
        """Write a value to a variable, and wait until it is stored.

        If the connection is lost before the answer, the same write is sent again
        for a while, and never done twice. A write that the server refused is not
        sent again: another one may have followed it, and the old value would win.

        Args:
            variable: The variable.
            value: Its new value.
            time: When it was produced, with its time zone. It is the time of the
                server unless it is given.
            give_up_after: How many seconds to insist until the server answers: 10
                unless it is given, and 600 at most.

        Raises:
            WriteUnknownError: When no answer came in time, so it may be done or
                not.
            Error: When it was not done.

        """
        return self.write_all(
            [(variable, value)], time=time, give_up_after=give_up_after
        )

    def write_all(
        self,
        values: Mapping[Variable, Data]
        | Mapping[str, Data]
        | Mapping[int, Data]
        | Iterable[tuple[Variable, Data]],
        *,
        time: datetime | None = None,
        give_up_after: float | None = None,
    ) -> Stored:
        """Write several values at once: all of them, or none.

        It is as `write`, with a dictionary of variables and values, or with pairs
        of them.
        """
        time_us = None if time is None else _micros(time)
        return self._core.write(_pairs(values), time_us, give_up_after)

    def follow_alarms(
        self,
        folder: str | int = "/",
        *,
        min_priority: AlarmPriority | None = None,
        with_hidden: bool = False,
        give_up_after: float | None = None,
    ) -> FollowingAlarms:
        """Follow the alarms of a folder that are not normal.

            alarms = plant.follow_alarms("/north")
            for news in alarms:
                print(len(alarms.list), "need attention")

        It never falls behind: when an alarm changes several times before the program
        takes it, only how it is at the end is given.

        Args:
            folder: The folder, by its path or by its id. It has the alarms of
                everything in it. It is the whole plant unless it is given.
            min_priority: Only alarms with this priority or a higher one.
            with_hidden: Also those that are shelved or out of service.
            give_up_after: How many seconds to insist on beginning, while there is
                no connection: 10 unless it is given.

        Raises:
            Error: When it could not begin.

        """
        followed = self._core.follow_alarms(
            _name(folder),
            0 if min_priority is None else priority_named(min_priority),
            with_hidden=with_hidden,
            give_up_after=give_up_after,
        )
        return FollowingAlarms(self._core, followed)

    def acknowledge(
        self,
        alarms: ActiveAlarm | Iterable[SeenAlarm],
        *,
        comment: str | None = None,
        give_up_after: float | None = None,
    ) -> None:
        """Say that somebody has seen some alarms and takes care of them.

        It needs the permission ``Acknowledge``. It is of the activation that they saw:
        if an alarm became active again after that, it is refused with ``"CONFLICT"``.
        One that somebody else acknowledged before is not an error.

        As the other things that are done with alarms, it is asked again for a while
        when the connection is lost before the answer: doing it twice changes nothing.

        Args:
            alarms: One of those that are followed, or several: 10,000 at most.
            comment: What to add, for the others to read.
            give_up_after: How many seconds to insist until the server answers: 10
                unless it is given.

        Raises:
            AlarmsError: When some were refused. It says which. The rest is done.
            Error: When it was not done.

        """
        named = seen(alarms)
        action = wire.AcknowledgeAlarms(
            alarms=[wire.SeenAlarm(alarm=alarm, seq=seq) for alarm, seq in named],
            comment=comment,
        )
        request = wire.ActOnAlarmsRequest(acknowledge=action)
        self._core.act([alarm for alarm, _ in named], request, give_up_after)

    def shelve(
        self,
        alarms: Alarm | Iterable[Alarm],
        duration: timedelta,
        reason: str,
        *,
        give_up_after: float | None = None,
    ) -> None:
        """Hide some alarms for a while, and say why.

        They are still watched, but notify nobody. It needs the permission ``Shelve``.
        The rest is as in `acknowledge`.
        """
        named = ids(alarms)
        action = wire.ShelveAlarms(
            alarms=named,
            duration_ms=int(seconds(duration.total_seconds(), 0) * 1000),
            reason=reason,
        )
        self._core.act(named, wire.ActOnAlarmsRequest(shelve=action), give_up_after)

    def unshelve(
        self, alarms: Alarm | Iterable[Alarm], *, give_up_after: float | None = None
    ) -> None:
        """Show some alarms that were shelved before their time, as `shelve`."""
        named = ids(alarms)
        action = wire.UnshelveAlarms(alarms=named)
        self._core.act(named, wire.ActOnAlarmsRequest(unshelve=action), give_up_after)

    def take_out_of_service(
        self,
        alarms: Alarm | Iterable[Alarm],
        reason: str,
        *,
        give_up_after: float | None = None,
    ) -> None:
        """Turn some alarms off until somebody puts them back in service.

        It is for when a machine is repaired, for example. It needs the permission
        ``EditAlarms``. The rest is as in `acknowledge`.
        """
        named = ids(alarms)
        action = wire.TakeAlarmsOutOfService(alarms=named, reason=reason)
        request = wire.ActOnAlarmsRequest(take_out_of_service=action)
        self._core.act(named, request, give_up_after)

    def put_back_in_service(
        self, alarms: Alarm | Iterable[Alarm], *, give_up_after: float | None = None
    ) -> None:
        """Turn some alarms on again, as `take_out_of_service`."""
        named = ids(alarms)
        action = wire.PutAlarmsBackInService(alarms=named)
        request = wire.ActOnAlarmsRequest(put_back_in_service=action)
        self._core.act(named, request, give_up_after)

    def log_out(self) -> None:
        """End the session of a person at the server, and close the client.

        Raises:
            Error: When the server could not be told. The client goes on open.

        """
        self._core.log_out()
        self.close()


class Driver(_Connected):
    """The program of an External driver at work. It comes from `connect_driver`.

    It gives Cokuyo the values that it reads from a machine or a system, and takes
    there what people and other programs write. It uses only the variables in the
    table of its driver. For the rest there is `Client`, with an account.

    It stays connected until it is closed. While no program is connected, the
    variables of the driver are marked as not trusted; when this one connects again,
    it gives them back the quality they had. A driver has one program at a time:
    another one with the same token replaces this one, which then gives
    `ReplacedError`.

    Several threads may use it at once, and they share one connection.
    """

    def publish(  # noqa: PLR0913
        self,
        variable: Variable,
        value: Data,
        *,
        time: datetime | None = None,
        quality: Quality = Quality.GOOD,
        reason: str | None = None,
        late: bool = False,
        give_up_after: float | None = None,
    ) -> None:
        """Give a variable the value that its device has, and wait until it is stored.

        If the connection is lost before the answer, it is sent again for a while, in
        the same order, and never stored twice.

        Args:
            variable: The variable.
            value: Its value.
            time: When the device produced it, with its time zone. It is now unless
                it is given.
            quality: Whether it can be trusted.
            reason: Why not, such as ``"COMMUNICATION_FAILURE"``, as `Value.reason`.
            late: It is an old value, such as one that the program kept while there
                was no connection. It only goes to the history, and what the variable
                has now does not change.
            give_up_after: How many seconds to insist until the server answers: 10
                unless it is given.

        Raises:
            WriteUnknownError: When no answer came in time, so it may be stored or
                not.
            Error: When it is not stored.

        """
        self.publish_all(
            [(variable, value)],
            time=time,
            quality=quality,
            reason=reason,
            late=late,
            give_up_after=give_up_after,
        )

    def publish_all(  # noqa: PLR0913
        self,
        values: Mapping[Variable, Data]
        | Mapping[str, Data]
        | Mapping[int, Data]
        | Iterable[tuple[Variable, Data]],
        *,
        time: datetime | None = None,
        quality: Quality = Quality.GOOD,
        reason: str | None = None,
        late: bool = False,
        give_up_after: float | None = None,
    ) -> None:
        """Give several values at once, in their order: all of them, or none.

        It is as `publish`, with a dictionary of variables and values, or with pairs
        of them: 10,000 at most. It is the fast way to give many.
        """
        pairs = _pairs(values)
        self._core.publish(
            [name for name, _ in pairs],
            [data for _, data in pairs],
            write_quality(quality, reason),
            time_us=None if time is None else _micros(time),
            is_late=late,
            give_up_after=give_up_after,
        )

    def set_quality(
        self,
        variables: Variable | Iterable[Variable],
        quality: Quality,
        *,
        reason: str | None = None,
        time: datetime | None = None,
        give_up_after: float | None = None,
    ) -> None:
        """Change only the quality of some variables, which keep the data they have.

        It is for when their device does not answer, and is as `publish` in the rest.
        """
        names = _names(variables)
        self._core.publish(
            names,
            [None] * len(names),
            write_quality(quality, reason),
            time_us=None if time is None else _micros(time),
            give_up_after=give_up_after,
        )

    def commands(
        self,
        variables: Variable | Iterable[Variable],
        *,
        give_up_after: float | None = None,
    ) -> Commands:
        """Take to the device the new values of some variables, whoever gives them.

        While the program is away, whoever writes one of them is told at once that
        the driver is not connected. The values that this driver gives do not come
        back.

        Args:
            variables: One variable, or several: 10,000 at most.
            give_up_after: How many seconds to insist on beginning, while there is
                no connection: 10 unless it is given.

        Raises:
            VariablesError: When some of them cannot be taken. It says which.
            Error: When it could not begin.

        """
        return Commands(
            self._core, self._core.commands(_names(variables), give_up_after)
        )


class _Followed(Generic[N]):
    """What a program follows, until it is closed.

    It gives its news in a ``for``, which never ends by itself: it ends when
    another thread closes it, or with an error when there will be no more news. The
    connection may be lost and come back many times without any error.
    """

    def __init__(self, core: Core, followed: Followed[N]) -> None:
        # While something is followed, its client goes on.
        self._core = core
        self._followed = followed

    def next(self, timeout: float | None = None) -> N | None:
        """Wait for the next news.

        Args:
            timeout: How many seconds to wait at most, or ``None`` to wait for as
                long as it takes.

        Returns:
            The news, or ``None`` when there were none in that time. They are not
            lost: they are given later.

        Raises:
            ClosedError: When it is closed.
            Error: When there will be no more news: the session ended, the server
                refused it, or every variable is lost.

        """
        news = self._followed.next(timeout)
        if news is None and self._followed.is_closed:
            message = "it is closed"
            raise ClosedError(message)
        return news

    def close(self) -> None:
        """Stop following. It may be called from another thread."""
        self._followed.close()

    def __del__(self) -> None:
        """Stop following, since nobody can take the news."""
        self._followed.close()

    def __iter__(self) -> Iterator[N]:
        """Give the news one by one."""
        return self

    def __next__(self) -> N:
        """Wait for the next news."""
        news = self._followed.next(None)
        if news is None:
            raise StopIteration
        return news

    def __enter__(self) -> Self:
        """Give this, which is closed at the end of the ``with``."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Stop following."""
        self.close()


class Following(_Followed[News]):
    """The last value of some variables. It comes from `Client.follow`."""


class FollowingEvery(_Followed[EveryNews]):
    """Every change of some variables. It comes from `Client.follow_every`."""

    _followed: Every

    @property
    def last_seq(self) -> int:
        """The last batch that was given.

        A program that wants to go on after a restart keeps it with its own data,
        once it has done its work with that batch, and gives it as the ``after`` of
        `Client.follow_every`.
        """
        return self._followed.last_seq


class FollowingAlarms(_Followed[AlarmNews]):
    """The alarms of a folder. It comes from `Client.follow_alarms`."""

    _followed: AlarmList

    @property
    def list(self) -> tuple[ActiveAlarm, ...]:
        """The whole list, as the last news left it.

        First are the alarms that nobody has acknowledged, then the most urgent ones,
        and then the newest.
        """
        return self._followed.list()


class Commands(_Followed[CommandNews]):
    """The new values for the device, in order. It comes from `Driver.commands`.

    None is skipped or given twice. What somebody writes while the program is not
    connected is refused, and never arrives late.
    """


def _pairs(
    values: Mapping[Variable, Data]
    | Mapping[str, Data]
    | Mapping[int, Data]
    | Iterable[tuple[Variable, Data]],
) -> list[tuple[Variable, Data]]:
    pairs = values.items() if isinstance(values, Mapping) else values
    return [(_name(variable), _data(value)) for variable, value in pairs]


def _names(variables: Variable | Iterable[Variable]) -> list[Variable]:
    # A text is also an iterable, of its letters.
    if isinstance(variables, int | str):
        return [_name(variables)]
    return [_name(variable) for variable in variables]


def _name(variable: Variable) -> Variable:
    if isinstance(variable, str):
        return variable
    if not isinstance(variable, int) or isinstance(variable, bool):
        kind = type(variable).__name__
        message = f"a variable is named by its path or its id, not by a {kind}"
        raise TypeError(message)
    if not 0 <= variable <= _LARGEST_ID:
        message = "an id is a positive integer of 64 bits"
        raise OverflowError(message)
    return variable


def _past(
    variables: Variable | Iterable[Variable],
    start: Moment,
    end: Moment | None,
    time_zone: str | None,
) -> wire.ReadHistoryRequest:
    names = _names(variables)
    return wire.ReadHistoryRequest(
        ids=[name for name in names if isinstance(name, int)],
        paths=[name for name in names if isinstance(name, str)],
        from_=moment(start),
        to="" if end is None else moment(end),
        time_zone=time_zone or "",
    )


def _in_order(
    request: wire.ReadEventsRequest,
    oldest_first: bool,  # noqa: FBT001
) -> wire.ReadEventsRequest:
    if oldest_first:
        request.order = wire.EventOrder.EVENT_ORDER_OLDEST_FIRST
    return request


def _file_format(name: str) -> int:
    formats = {
        "csv": wire.HistoryFormat.HISTORY_FORMAT_CSV,
        "parquet": wire.HistoryFormat.HISTORY_FORMAT_PARQUET,
    }
    if name not in formats:
        message = 'a file is "csv" or "parquet"'
        raise InvalidError(message)
    return formats[name]


def _micros(time: datetime) -> int:
    """Give the microseconds since 1970, in UTC."""
    if time.utcoffset() is None:
        message = "the time of a value needs its time zone"
        raise InvalidError(message)
    return (time - EPOCH) // timedelta(microseconds=1)


def _data(value: object) -> Data:
    """Give the plain value of a number of another library, such as NumPy."""
    if isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Integral):
        return int(value)
    if isinstance(value, Real):
        return float(value)
    message = f"a value is a bool, an int, a float or a str, not {type(value).__name__}"
    raise TypeError(message)
