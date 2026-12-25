"""What a client does, for `_client.py`, which is what programs use."""

from __future__ import annotations

import random
import time
import weakref
from typing import TYPE_CHECKING, Any, TypeVar

from cokuyo import _protocol as wire
from cokuyo._alarm_list import AlarmList
from cokuyo._auth import Auth
from cokuyo._engine import engine, now
from cokuyo._errors import (
    AlarmsError,
    ClosedError,
    Error,
    InvalidError,
    ServerError,
    another_answer,
    not_understood,
    read_error,
    server_error,
)
from cokuyo._events import EventPages, Verified, read_event, read_problem
from cokuyo._every import Commands, Every
from cokuyo._feed import MAX_ITEMS, Followed, Names, each, seconds, variables_error
from cokuyo._history import HistoryFile, HistoryValues, in_utc, read_past
from cokuyo._latest import Latest
from cokuyo._live import PATIENCE, Live
from cokuyo._publisher import MAX_READINGS, Item, readings, wire_data
from cokuyo._rest import Http, Server
from cokuyo._tls import Tls
from cokuyo._values import Reading, Stored, read_time, read_value
from cokuyo._wire import Message, varint

if TYPE_CHECKING:
    from collections.abc import Coroutine, Iterable

    from cokuyo._auth import Login
    from cokuyo._events import Event
    from cokuyo._history import Past
    from cokuyo._values import Connection, Data, Variable

T = TypeVar("T")
A = TypeVar("A", bound=Message)
F = TypeVar("F", bound=Followed[Any])

# How long the server remembers a write, in seconds.
_REMEMBERED = 600.0

# How many events a page has at most.
_PAGE = 1_000

_GOOD = (int(wire.Quality.QUALITY_GOOD), 0)

_WRITE_IDS = random.SystemRandom()


class Core:
    """A client. When nobody has it, its connection ends."""

    def __init__(
        self, address: str, login: Login, authorities: bytes | None, key: str | None
    ) -> None:
        http = Http(Server(address), Tls(authorities, key))
        self.engine = engine()
        self._is_closed = False
        self._auth = Auth(self.engine, http, login)
        self._live: Live
        self._kept: weakref.WeakSet[Any] = weakref.WeakSet()
        """What is closed with it."""
        self._ids: dict[str, int] = {}
        """The id of each path that a driver published."""

        async def begin() -> Live:
            await self._auth.log_in()
            return Live(self.engine, self._auth, is_driver=login.is_driver)

        self._live = self.engine.wait(begin())

    def __del__(self) -> None:
        """End the connection."""
        if hasattr(self, "_live"):
            self.engine.tell(self._live.close)

    def close(self) -> None:
        """Close it, and all that it follows."""
        if self._is_closed or not self.engine.is_here:
            return
        self._is_closed = True
        for one in tuple(self._kept):
            one.close()
        self.engine.tell(self._live.close)

    def keep(self, one: object) -> None:
        """Close something when the client is closed."""
        self._kept.add(one)

    def check(self) -> None:
        """Refuse to work when it is closed."""
        self.engine.check()
        if self._is_closed:
            message = "the client is closed"
            raise ClosedError(message)

    def wait(self, action: Coroutine[Any, Any, T]) -> T:
        """Do something, and wait until it is done."""
        try:
            self.check()
        except BaseException:
            action.close()
            raise
        return self.engine.wait(action)

    def connection(self) -> Connection:
        """Give how the live connection is."""
        self.check()
        return self._live.connection

    def log_out(self) -> None:
        """End the session."""
        self.wait(self._auth.log_out())

    # Values.

    def read(
        self, variables: list[Variable], give_up_after: float | None
    ) -> list[Reading]:
        """Read what some variables have now."""
        answers = self.wait(self._ask_for(variables, seconds(give_up_after, PATIENCE)))
        found, refused = [], []
        for name, answer in zip(variables, answers, strict=True):
            if isinstance(answer, ServerError):
                refused.append((name, answer))
            else:
                value = read_value(answer.value)
                found.append(Reading(name, answer.variable, value))
        if refused:
            raise variables_error(refused, "read")
        return found

    async def _ask_for(
        self, variables: list[Variable], patience: float
    ) -> list[wire.CurrentValue | ServerError]:
        """Give what each variable has now, in the order of the program."""
        found: dict[int, wire.CurrentValue | ServerError] = {}
        position = 0
        while position < len(variables):
            names = Names()
            while position < len(variables) and not names.is_full():
                names.add(position, variables[position])
                position += 1
            read = wire.ReadValuesRequest(ids=names.ids, paths=names.paths)
            reply = await self._live.ask(
                wire.Request(read_values=read), patience=patience
            )
            if reply.read_values is None:
                raise another_answer()
            found.update(each(names.positions(), reply.read_values.variables))
        return [found[position] for position in range(len(variables))]

    def write(
        self,
        values: list[tuple[Variable, Data]],
        time_us: int | None,
        give_up_after: float | None,
    ) -> Stored:
        """Write some values, all or none."""
        patience = seconds(give_up_after, PATIENCE)
        if patience > _REMEMBERED:
            message = (
                "a write can be insisted on for 10 minutes at most, which is how long "
                "the server remembers it"
            )
            raise InvalidError(message)
        write_id = _WRITE_IDS.getrandbits(64)
        request = wire.WriteValuesRequest(
            write_id=write_id,
            values=[
                wire.NewValue(
                    variable=wire.VariableRef(id=name)
                    if isinstance(name, int)
                    else wire.VariableRef(path=name),
                    data=wire_data(data),
                    source_time_us=time_us,
                )
                for name, data in values
            ],
        )
        reply = self.wait(
            self._live.ask(
                wire.Request(write_values=request), patience=patience, is_write=True
            )
        )
        if reply.write_values is None:
            raise another_answer()
        return Stored(reply.write_values.seq, write_id)

    # What is followed.

    def _follow(self, what: F, give_up_after: float | None) -> F:
        self.wait(self._live.follow(what, seconds(give_up_after, PATIENCE)))
        self.keep(what)
        return what

    def follow(
        self,
        variables: list[Variable],
        interval: float | None,
        give_up_after: float | None,
    ) -> Latest:
        """Follow the last value of some variables."""
        _some(variables)
        millis = None
        if interval is not None:
            millis = min(int(seconds(interval, 0) * 1000), 0xFFFFFFFF)
        return self._follow(Latest(self._live, variables, millis), give_up_after)

    def follow_every(
        self, variables: list[Variable], after: int | None, give_up_after: float | None
    ) -> Every:
        """Follow every change of some variables."""
        _some(variables)
        return self._follow(Every(self._live, variables, after), give_up_after)

    def follow_alarms(
        self,
        folder: str | int,
        min_priority: int,
        *,
        with_hidden: bool,
        give_up_after: float | None,
    ) -> AlarmList:
        """Follow the alarms of a folder."""
        named = (
            wire.FolderRef(id=folder)
            if isinstance(folder, int)
            else wire.FolderRef(path=folder)
        )
        alarms = AlarmList(self._live, named, min_priority, with_hidden=with_hidden)
        return self._follow(alarms, give_up_after)

    def commands(
        self, variables: list[Variable], give_up_after: float | None
    ) -> Commands:
        """Take the commands of a driver."""
        _some(variables)
        commands = Commands(self._live, variables, self._answer)
        return self._follow(commands, give_up_after)

    # What a driver gives.

    def publish(  # noqa: PLR0913
        self,
        names: list[Variable],
        data: Iterable[Data | None],
        quality: tuple[int, int],
        *,
        time_us: int | None = None,
        is_late: bool = False,
        give_up_after: float | None = None,
    ) -> None:
        """Publish some values, or only their quality, and wait until it is stored."""
        patience = seconds(give_up_after, PATIENCE)
        if time_us is None:
            time_us = _micros_now()
        self.check()
        if not names:
            return
        if len(names) > MAX_READINGS:
            message = f"at most {MAX_READINGS} values can be published at once"
            raise InvalidError(message)
        until = now() + patience
        ids = self._find(names, patience)
        parts = readings(zip(ids, data, strict=True), time_us, quality)
        item = Item(parts, ids, quality, is_late)
        try:
            left = max(0.0, until - now())
            unknown = self.wait(self._live.publish(item, left))
        except ServerError:
            self._forget(names)
            raise
        if unknown:
            self._forget(names)
            for name, id_ in zip(names, ids, strict=True):
                if id_ in unknown:
                    why = "it was removed; the others are stored"
                    raise _of_name(name, server_error("NOT_FOUND", why))

    def _find(self, names: list[Variable], patience: float) -> list[int]:
        """Give the id of each variable. The server says those that are not known."""
        known = self._ids
        missing = [
            name for name in names if not isinstance(name, int) and name not in known
        ]
        if not missing:
            return [name if isinstance(name, int) else known[name] for name in names]
        found = dict(known)
        answers = self.wait(self._ask_for([*missing], patience))
        for name, answer in zip(missing, answers, strict=True):
            if isinstance(answer, ServerError):
                raise _of_name(name, answer)
            known[name] = found[name] = answer.variable
        return [name if isinstance(name, int) else found[name] for name in names]

    def _forget(self, names: list[Variable]) -> None:
        # Their paths may be of other variables now.
        for name in names:
            if isinstance(name, str):
                self._ids.pop(name, None)

    def _answer(
        self, variable: int, write_id: int | None, seq: int, why: str | None
    ) -> None:
        """Tell what came of a command."""
        result = wire.WriteResult(
            write_id=write_id,
            seq=seq,
            source_time_us=_micros_now(),
            applied=why is None,
            failure=why or "",
        )
        reading = wire.Reading(variable=variable, write_result=result).encode()
        parts = [b"\x12" + varint(len(reading)) + reading]
        # If the variable was removed, there is nobody to tell.
        self.wait(self._live.publish(Item(parts, [], _GOOD), PATIENCE))

    # Alarms.

    def act(
        self,
        ids: list[int],
        request: wire.ActOnAlarmsRequest,
        give_up_after: float | None,
    ) -> None:
        """Do something to some alarms."""
        patience = seconds(give_up_after, PATIENCE)
        self.check()
        if not ids:
            return
        if len(ids) > MAX_ITEMS:
            message = f"something can be asked of {MAX_ITEMS} alarms at once at most"
            raise InvalidError(message)
        asked = wire.Request(act_on_alarms=request)
        reply = self.wait(self._live.ask(asked, patience=patience, is_write=True))
        if reply.act_on_alarms is None:
            raise another_answer()
        results = reply.act_on_alarms.results
        if len(results) != len(ids):
            why = "some alarms have no answer"
            raise not_understood(why)
        refused = tuple(
            (id_, read_error(result.error))
            for id_, result in zip(ids, results, strict=True)
            if result.error is not None
        )
        if refused:
            id_, error = refused[0]
            count = len(refused)
            text = "an alarm is" if count == 1 else f"{count} alarms are"
            message = f"{text} refused: {id_}: {error}"
            raise AlarmsError(message, refused)

    # The past, and what happened.

    def history(self, request: wire.ReadHistoryRequest) -> Past:
        """Ask for what some variables had."""
        answer = self._auth.call(request, wire.ReadHistoryResponse)
        return read_past(self.wait(answer))

    def history_values(self, request: wire.ReadHistoryRequest) -> HistoryValues:
        """Ask for every value that some variables had, page by page."""
        self.check()
        request.mode = wire.HistoryReadMode.HISTORY_READ_MODE_RAW
        is_over = False

        async def read() -> Past | None:
            nonlocal is_over
            if is_over:
                return None
            answer = await self._auth.call(request, wire.ReadHistoryResponse)
            # Every page is of the same range, also when it ends now.
            request.from_ = in_utc(answer.from_us)
            request.to = in_utc(answer.to_us)
            request.cursor = answer.next_cursor
            is_over = not answer.next_cursor
            return read_past(answer)

        return HistoryValues(self, read)

    def download(
        self, request: wire.ExportHistoryRequest | wire.ExportEventsRequest
    ) -> HistoryFile:
        """Begin to download a file."""
        file = self.wait(self._auth.download(request))
        return HistoryFile(self, file.next, file.close)

    def events(self, request: wire.ReadEventsRequest, limit: int) -> tuple[Event, ...]:
        """Ask for the first events that match."""

        async def read() -> list[wire.Event]:
            found: list[wire.Event] = []
            while len(found) < limit:
                request.page_size = min(limit - len(found), _PAGE)
                answer = await self._auth.call(request, wire.ReadEventsResponse)
                found += answer.events
                request.cursor = answer.next_cursor
                if not request.cursor:
                    break
            return found

        return tuple(read_event(event) for event in self.wait(read()))

    def event_pages(self, request: wire.ReadEventsRequest) -> EventPages:
        """Ask for every event that matches, page by page."""
        self.check()
        request.page_size = _PAGE
        is_over = False

        async def read() -> tuple[Event, ...] | None:
            nonlocal is_over
            if is_over:
                return None
            answer = await self._auth.call(request, wire.ReadEventsResponse)
            request.cursor = answer.next_cursor
            is_over = not answer.next_cursor
            return tuple(read_event(event) for event in answer.events)

        return EventPages(self, read)

    def verify_events(self, request: wire.VerifyEventsRequest) -> Verified:
        """Check the chain of a journal."""

        async def verify() -> Verified:
            since: str | None = None
            entries = 0
            last_time = None
            while True:
                part = await self._auth.call(request, wire.VerifyEventsResponse)
                since = part.after if since is None else since
                entries += part.entries
                if part.last_us is not None:
                    last_time = read_time(part.last_us)
                if part.complete or part.problem is not None:
                    found = part.problem
                    problem = None if found is None else read_problem(found)
                    return Verified(since, entries, part.last, last_time, problem)
                request.after = part.last

        return self.wait(verify())


def _micros_now() -> int:
    return time.time_ns() // 1000


def _some(variables: list[Variable]) -> None:
    if not variables:
        message = "there is nothing to follow"
        raise InvalidError(message)


def _of_name(name: Variable, error: ServerError) -> Error:
    """Say which variable an error is about, when the server does not."""
    if error.target is not None or isinstance(name, int):
        return error
    return server_error(
        error.code,
        error.message,
        name,
        is_retryable=error.is_retryable,
        retry_after=error.retry_after,
        items=error.items,
    )
