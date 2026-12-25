"""Keeps one connection for everything that a program asks and follows.

It opens another when that one is lost, and then goes on where it was.
"""

from __future__ import annotations

import asyncio
import random
from collections import deque
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING, Any

from cokuyo import _protocol as wire
from cokuyo._engine import LOG, now
from cokuyo._errors import (
    ClosedError,
    Error,
    ServerError,
    again,
    as_not_connected,
    no_answer,
    not_connected,
    not_understood,
    read_error,
    write_unknown,
)
from cokuyo._publisher import Item, Publisher
from cokuyo._socket import Failure, Socket, Then, failure, open_socket
from cokuyo._values import Connection

if TYPE_CHECKING:
    from cokuyo._auth import Auth, Token
    from cokuyo._engine import Engine
    from cokuyo._feed import Followed

# How long to insist when the program does not say, in seconds.
PATIENCE = 10.0

# How many requests wait for an answer at the same time. The server does not read more
# than 64.
_MAX_REQUESTS = 60

# The longest wait before connecting again, in seconds.
_MAX_WAIT = 30.0

# How long a connection lasts to be a good one, in seconds. Then the waits start from
# the shortest again.
_STEADY = 30.0

# How long to wait, in seconds, before asking again for a subscription or a token that
# the server could not give.
_AGAIN = 5.0

# How often to look at the clock that goes on while the machine sleeps, in seconds.
_LOOK = 60.0


@dataclass(slots=True, eq=False)
class _Ask:
    """Something asked once."""

    request: wire.Request
    is_write: bool
    """Whether it changes something, so that it matters if it was done."""
    until: float
    done: asyncio.Future[wire.Reply]
    is_sent: bool = False
    """Whether it was sent on this connection."""
    times_sent: int = 0
    """On how many it was sent. After the first, the server may have done it."""

    def finish(self, answer: wire.Reply | Error) -> None:
        """Give the answer of the server."""
        # The server looks first at whether it did it before, but in a fault it says
        # nothing of the first time.
        if (
            self.is_write
            and self.times_sent > 1
            and isinstance(answer, Error)
            and _is_fault(answer)
        ):
            answer = write_unknown()
        if self.done.done():
            return
        if isinstance(answer, Error):
            self.done.set_exception(again(answer))
        else:
            self.done.set_result(answer)

    def give_up(self, why: Error) -> None:
        """Say that it will not be sent again, and why."""
        self.finish(write_unknown() if self.is_write and self.times_sent else why)


def _is_fault(error: Error) -> bool:
    if isinstance(error, ServerError):
        return error.code in {"UNAVAILABLE", "INTERNAL"}
    return True


class _Place(Enum):
    """Where something followed is on this connection."""

    WANTED = auto()
    """It has to be asked for."""
    WAITING = auto()
    """The server cannot give it for a while."""
    ASKED = auto()
    OPEN = auto()
    PAUSED = auto()
    """The program has too much to take, so it is closed for now."""


@dataclass(slots=True, eq=False)
class _Entry:
    """Something followed, and where it is."""

    what: Followed[Any]
    opening: asyncio.Future[None] | None
    """Whoever waits for it to be open for the first time."""
    until: float
    place: _Place = _Place.WANTED
    number: int = 0
    """The number of the subscription, while it is asked for or open."""

    def end(self, why: Error) -> None:
        """Say that it is not followed any more."""
        opening, self.opening = self.opening, None
        if opening is not None and not opening.done():
            opening.set_exception(again(why))
        self.what.end(why)


class _For(Enum):
    """What an answer is for, when it is of nothing that the program asked."""

    TOKEN = auto()
    NOTHING = auto()


@dataclass(slots=True, eq=False)
class _Line:
    """What there is while a connection lasts."""

    socket: Socket
    waiting: dict[int, _Ask | _Entry | _For] = field(default_factory=dict)
    """What each request that was sent is for."""
    subscriptions: dict[int, _Entry] = field(default_factory=dict)
    last_number: int = 0


class Live:
    """The live channel of a client. It works in the thread of the engine."""

    def __init__(self, engine: Engine, auth: Auth, *, is_driver: bool) -> None:
        self.engine = engine
        self.auth = auth
        self.connection = Connection("idle", None)
        """How it is, for the program to look at."""
        self._publisher = Publisher(self._changed) if is_driver else None
        self._asks: dict[int, _Ask] = {}
        """In the order they were asked, by the number that each one keeps."""
        self._to_send: deque[tuple[int, _Ask]] = deque()
        self._followed: dict[Followed[Any], _Entry] = {}
        self._last_request = 0
        self._line: _Line | None = None
        self._failed: Error | None = None
        """Why there is no connection."""
        self._over: Error | None = None
        """Why nothing more can be asked."""
        self._work: asyncio.Task[None] | None = None
        self._forget = engine.at_end(self._leave)
        if is_driver:
            self._changed()

    # What the program wants.

    async def ask(
        self, request: wire.Request, *, patience: float, is_write: bool = False
    ) -> wire.Reply:
        """Ask something once, and wait for its answer."""
        self._check()
        until = now() + patience
        done: asyncio.Future[wire.Reply] = self.engine.loop.create_future()
        ask = _Ask(request, is_write, until, done)
        number = self._next_request()
        request.request_id = number
        self._asks[number] = ask
        self._to_send.append((number, ask))
        late = self.engine.loop.call_later(patience, self._late, number, ask)
        try:
            self._changed()
            return await done
        finally:
            late.cancel()
            if not ask.is_sent:
                self._asks.pop(number, None)

    async def follow(self, what: Followed[Any], patience: float) -> None:
        """Follow something, and wait until it is open."""
        self._check()
        opening: asyncio.Future[None] = self.engine.loop.create_future()
        entry = _Entry(what, opening, now() + patience)
        self._followed[what] = entry
        late = self.engine.loop.call_later(patience, self._late_to_open, entry)
        try:
            self._changed()
            await opening
        except BaseException:
            self.unfollow(what)
            raise
        finally:
            late.cancel()

    def unfollow(self, what: Followed[Any]) -> None:
        """Stop following something."""
        entry = self._followed.pop(what, None)
        if entry is not None and entry.place is _Place.OPEN and self._line is not None:
            self._unsubscribe(self._line, entry)
            self._changed()

    def resume(self, what: Followed[Any]) -> None:
        """Go on with something that the program had too much of."""
        entry = self._followed.get(what)
        if entry is not None and entry.place is _Place.PAUSED:
            entry.place = _Place.WANTED
            self._changed()

    async def publish(self, item: Item, patience: float) -> list[int]:
        """Publish something, and give the variables that no longer exist."""
        self._check()
        if self._publisher is None:
            message = "it is not a driver"
            raise ClosedError(message)
        item.until = now() + patience
        item.done = self.engine.loop.create_future()
        self._publisher.add(item)
        late = self.engine.loop.call_later(patience, self._late_to_publish, item)
        try:
            self._changed()
            return await item.done
        finally:
            late.cancel()

    def close(self) -> None:
        """End everything."""
        if self._over is None:
            message = "the client is closed"
            self._over = ClosedError(message)
        self._stop(self._over)
        self._leave()
        self.connection = Connection("idle", None)

    def _leave(self) -> None:
        """Close the connection, without a word to the program."""
        self._forget()
        if self._work is not None:
            self._work.cancel()

    def _check(self) -> None:
        if self._over is not None:
            raise again(self._over)

    # What the program waits for until it is late.

    def _not_done(self) -> Error:
        """Say why something was not sent."""
        if self._failed is not None:
            return as_not_connected(self._failed)
        why = "the server takes too long"
        return not_connected(why)

    def _late(self, number: int, ask: _Ask) -> None:
        self._asks.pop(number, None)
        is_waiting = ask.is_sent and self._failed is None
        ask.give_up(no_answer() if is_waiting else self._not_done())

    def _late_to_open(self, entry: _Entry) -> None:
        if entry.opening is not None and entry.what in self._followed:
            del self._followed[entry.what]
            # If it opens later, there is nobody to follow it, so it is closed.
            entry.end(no_answer() if self._failed is None else self._not_done())

    def _late_to_publish(self, item: Item) -> None:
        if self._publisher is not None:
            self._publisher.late(item, self._not_done())

    # The connection.

    def _changed(self) -> None:
        """There may be something to send."""
        if self._line is not None:
            self._send(self._line)
        elif self._work is None and self._over is None:
            self._work = self.engine.start(self._connect())

    async def _connect(self) -> None:  # noqa: C901
        """Keep a connection while something needs it."""
        attempts = 0
        refused: Token | None = None
        while self._publisher is not None or self._asks or self._followed:
            if self._failed is None:
                self.connection = Connection("connecting", None)
            began = self.engine.loop.time()
            try:
                socket = await open_socket(self.auth, refused)
                refused = None
                began = self.engine.loop.time()
                failed = await self._serve(socket)
                if failed.then is Then.WITH_ANOTHER_TOKEN:
                    refused = socket.token
                if self.engine.loop.time() - began >= _STEADY:
                    attempts = 0
            except Failure as why:
                failed, refused = why, None
            except Exception as error:  # noqa: BLE001
                LOG.exception("the connection failed in a way that is not known")
                failed, refused = Failure(not_connected(error), Then.LATER), None
            self._lost(failed.error)
            if failed.then is Then.STOP:
                LOG.warning("the server cannot be used, error: %s", failed.error)
                self._stop(failed.error)
                if self._publisher is not None:
                    # If it was replaced, it would take the place of the other one.
                    self._over = failed.error
                    return
                continue
            wait = min(_MAX_WAIT, 2.0 ** min(attempts, 5)) * random.uniform(0.75, 1.25)  # noqa: S311
            if failed.then is Then.LATER:
                wait = max(wait, failed.wait)
            elif attempts == 0:
                wait = 0.0
            attempts += 1
            LOG.warning(
                "there is no connection with the server, error: %s, wait: %.1f s",
                failed.error,
                wait,
            )
            await asyncio.sleep(wait)
        self._work = None
        self._failed = None
        self.connection = Connection("idle", None)

    async def _serve(self, socket: Socket) -> Failure:
        """Use a connection until it fails."""
        self._failed = None
        self.connection = Connection("open", None)
        line = _Line(socket)
        renewing = self.engine.start(self._renew(line))
        try:
            if self._publisher is not None:
                self._publisher.opened(socket.last_publish)
            self._line = line
            self._send(line)
            while True:
                self._receive(line, await socket.next())
                self._send(line)
        except Failure as failed:
            return failed
        finally:
            self._line = None
            renewing.cancel()
            socket.close()

    async def _renew(self, line: _Line) -> None:
        """Give the server each new token before the one that it has ends."""
        at = line.socket.token.renew_at
        while True:
            await asyncio.sleep(1)
            while (left := at - now()) > 0:  # noqa: ASYNC110
                await asyncio.sleep(min(left, _LOOK))
            try:
                token = await self.auth.token()
            except Error as error:
                # The connection goes on until the one that it has ends.
                LOG.warning("there is no new token yet, error: %s", error)
                at = now() + _AGAIN
                continue
            at = token.renew_at
            line.socket.token = token
            refresh = wire.RefreshSessionRequest(access_token=token.secret)
            request = wire.Request(refresh_session=refresh)
            try:
                self._request(line, request, _For.TOKEN)
            except Error as error:
                LOG.warning("the token is too large, error: %s", error)

    def _lost(self, why: Error) -> None:
        self._failed = why
        self.connection = Connection("lost", again(why))
        for number, ask in tuple(self._asks.items()):
            ask.is_sent = False
            if ask.done.done():
                del self._asks[number]
        self._to_send = deque(self._asks.items())
        for entry in tuple(self._followed.values()):
            if entry.place is not _Place.PAUSED:
                entry.place = _Place.WANTED
            entry.what.lost()
        if self._publisher is not None:
            self._publisher.lost()

    def _stop(self, why: Error) -> None:
        """Give up on everything. Connecting again would be useless."""
        asks, self._asks = self._asks, {}
        self._to_send.clear()
        for ask in asks.values():
            ask.give_up(why)
        followed, self._followed = self._followed, {}
        for entry in followed.values():
            entry.end(why)
        if self._publisher is not None:
            self._publisher.stop(why)

    # What is sent.

    def _next_request(self) -> int:
        self._last_request += 1
        return self._last_request

    def _request(
        self, line: _Line, request: wire.Request, waiting: _Ask | _Entry | _For
    ) -> None:
        if not request.request_id:
            request.request_id = self._next_request()
        line.socket.send(wire.ClientMessage(request=request).encode())
        line.waiting[request.request_id] = waiting

    def _room(self, line: _Line) -> int:
        published = 0 if self._publisher is None else self._publisher.in_flight
        return _MAX_REQUESTS - len(line.waiting) - published

    def _send(self, line: _Line) -> None:
        """Send what is not on this connection yet, as far as there is room."""
        for entry in tuple(self._followed.values()):
            if entry.place is not _Place.WANTED:
                continue
            if self._room(line) <= 0:
                return
            line.last_number += 1
            entry.number = line.last_number
            entry.place = _Place.ASKED
            line.subscriptions[entry.number] = entry
            try:
                self._request(line, entry.what.subscribe(entry.number), entry)
            except Error as error:
                self._followed.pop(entry.what, None)
                entry.end(error)
        while self._to_send and self._room(line) > 0:
            number, ask = self._to_send.popleft()
            if ask.done.done():
                self._asks.pop(number, None)
            elif ask.until <= now():
                # The machine slept meanwhile.
                self._late(number, ask)
            else:
                self._send_ask(line, number, ask)
        if self._publisher is not None:
            why = self._not_done()
            self._publisher.send(self._room(line), line.socket.send, why)

    def _send_ask(self, line: _Line, number: int, ask: _Ask) -> None:
        try:
            self._request(line, ask.request, ask)
        except Error as error:
            self._asks.pop(number, None)
            ask.give_up(error)
        else:
            ask.is_sent = True
            ask.times_sent += 1

    def _unsubscribe(self, line: _Line, entry: _Entry) -> None:
        line.subscriptions.pop(entry.number, None)
        unsubscribe = wire.UnsubscribeRequest(subscription=entry.number)
        self._request(line, wire.Request(unsubscribe=unsubscribe), _For.NOTHING)

    # What is received.

    def _receive(self, line: _Line, message: wire.ServerMessage) -> None:
        if message.update is not None:
            self._give(line, message.update.subscription, message)
        elif message.reply is not None:
            self._answered(line, message.reply)
        elif message.stored is not None:
            if self._publisher is not None:
                stored = message.stored
                self._publisher.answered(stored.number, stored.unknown_variables)
        elif message.not_stored is not None:
            error: Error
            if message.not_stored.error is None:
                why = "it did not store something without a reason"
                error = not_understood(why)
            else:
                error = read_error(message.not_stored.error)
            if self._publisher is not None:
                self._publisher.answered(message.not_stored.number, error)
        elif message.alarm_update is not None:
            self._give(line, message.alarm_update.subscription, message)
        elif message.gap is not None:
            self._give(line, message.gap.subscription, message)
        else:
            LOG.debug("the server said something that is not used")

    def _give(self, line: _Line, number: int, message: wire.ServerMessage) -> None:
        entry = line.subscriptions.get(number)
        # It may be of a subscription that has just been closed.
        if entry is None or self._followed.get(entry.what) is not entry:
            return
        entry.what.receive(message)
        if entry.place is _Place.OPEN and entry.what.is_full():
            entry.place = _Place.PAUSED
            self._unsubscribe(line, entry)

    def _answered(self, line: _Line, reply: wire.Reply) -> None:
        waiting = line.waiting.pop(reply.request_id, None)
        if waiting is None:
            why = "an answer to nothing that was asked"
            raise failure(not_understood(why))
        answer: wire.Reply | Error = reply
        if reply.error is not None:
            answer = read_error(reply.error)
        elif all(getattr(reply, name) is None for name in reply.__slots__[1:]):
            why = "an answer without a result"
            answer = not_understood(why)
        if isinstance(waiting, _Ask):
            # It may have been given up on.
            self._asks.pop(reply.request_id, None)
            waiting.finish(answer)
        elif isinstance(waiting, _Entry):
            self._opened(line, waiting, answer)
        elif isinstance(answer, Error):
            if waiting is _For.TOKEN:
                raise Failure(answer, Then.WITH_ANOTHER_TOKEN)
            LOG.debug("a subscription could not be closed, error: %s", answer)

    def _opened(self, line: _Line, entry: _Entry, answer: wire.Reply | Error) -> None:
        if self._followed.get(entry.what) is not entry:
            # The program stopped following it meanwhile.
            self._unsubscribe(line, entry)
            return
        try:
            if isinstance(answer, Error):
                raise answer
            entry.what.answered(answer)
            if (rest := entry.what.more(entry.number)) is not None:
                self._request(line, rest, entry)
                return
            entry.what.opened()
        except Error as error:
            self._unsubscribe(line, entry)
            if isinstance(error, ServerError) and error.is_retryable:
                LOG.warning("a subscription has to wait, error: %s", error)
                after = error.retry_after
                wait = _AGAIN if after is None else after.total_seconds()
                entry.what.lost()
                entry.place = _Place.WAITING
                self.engine.loop.call_later(wait, self._waited, entry)
            else:
                self._followed.pop(entry.what, None)
                entry.end(error)
            return
        entry.place = _Place.OPEN
        opening, entry.opening = entry.opening, None
        if opening is not None and not opening.done():
            opening.set_result(None)

    def _waited(self, entry: _Entry) -> None:
        if entry.place is _Place.WAITING:
            entry.place = _Place.WANTED
            self._changed()
