"""One connection of the live channel."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING

from websockets.client import ClientProtocol
from websockets.exceptions import InvalidStatus
from websockets.frames import Frame, Opcode
from websockets.protocol import State
from websockets.uri import parse_uri

from cokuyo import _protocol as wire
from cokuyo._auth import CLIENT
from cokuyo._engine import LOG
from cokuyo._errors import (
    Error,
    InvalidError,
    NoAnswerError,
    NotConnectedError,
    NotUnderstoodError,
    ReplacedError,
    ServerError,
    is_of_the_token,
    not_connected,
    not_understood,
    read_error,
)
from cokuyo._rest import CONNECTING, open_stream
from cokuyo._version import __version__
from cokuyo._wire import DecodeError

if TYPE_CHECKING:
    from asyncio import StreamReader, StreamWriter

    from cokuyo._auth import Auth, Token

_PATH = "/api/v1/live"

_PROTOCOL = wire.ProtocolVersion(major=1, minor=0)

# The codes of a closed connection are this one and the number of the reason.
_CLOSE_CODES = 4000

# After how many pings that do not arrive the connection is lost.
_MISSED_PINGS = 3

# How often the server says something, in seconds, when it does not tell.
_PING_INTERVAL = 10.0

# How long the server may take nothing of what is sent.
_STUCK = 60.0

# What arrived while the program did something else is still to be read.
_LAST_CHANCE = 0.1

# The largest message that is taken from a server.
_MAX_MESSAGE = 64 * 1024 * 1024

_PART = 256 * 1024

_BINARY = (Opcode.BINARY, Opcode.CONT)

_PONG = wire.ClientMessage(pong=wire.Pong()).encode()

# What `websockets` would log has the token inside.
_NO_LOG = logging.Logger("cokuyo.socket", logging.CRITICAL)  # noqa: LOG001

Reason = wire.GoodbyeReason


class Then(Enum):
    """What to do after a connection fails."""

    AT_ONCE = auto()
    WITH_ANOTHER_TOKEN = auto()
    LATER = auto()
    STOP = auto()


@dataclass(slots=True, eq=False)
class Failure(Exception):  # noqa: N818
    """Why there is no connection, and what to do then."""

    error: Error
    then: Then
    wait: float = 0.0
    """How long to wait at least, in seconds."""


def failure(error: Error) -> Failure:
    """Say what to do after an error."""
    if isinstance(error, ServerError):
        may_pass = error.code in {"UNAVAILABLE", "RATE_LIMITED", "INTERNAL"}
        if may_pass or error.is_retryable:
            after = error.retry_after
            wait = 0.0 if after is None else after.total_seconds()
            return Failure(error, Then.LATER, wait)
    elif isinstance(error, NotConnectedError | NoAnswerError | NotUnderstoodError):
        return Failure(error, Then.LATER)
    return Failure(error, Then.STOP)


_CLOSED = "the server closed the connection"

_WHY = {
    Reason.GOODBYE_REASON_TOKEN_EXPIRED: (
        "the access token expired",
        Then.WITH_ANOTHER_TOKEN,
    ),
    Reason.GOODBYE_REASON_REVOKED: (
        "the session or its token was revoked",
        Then.WITH_ANOTHER_TOKEN,
    ),
    Reason.GOODBYE_REASON_PERMISSIONS_CHANGED: (
        "the permissions of the account or of the driver changed",
        Then.AT_ONCE,
    ),
    Reason.GOODBYE_REASON_SHUTTING_DOWN: ("the server is stopping", Then.AT_ONCE),
    Reason.GOODBYE_REASON_TOO_SLOW: (
        "this program did not take what the server sent",
        Then.LATER,
    ),
}


def closed(reason: int, said: wire.Error | None = None) -> Failure:
    """Say why the server closed the connection."""
    told = None if said is None else read_error(said)
    if reason == Reason.GOODBYE_REASON_REFUSED:
        if told is None:
            why = "it refused the session without a reason"
            return failure(not_understood(why))
        return failure(told)
    if reason == Reason.GOODBYE_REASON_REPLACED:
        message = "another program connected with the token of the same External driver"
        return Failure(ReplacedError(message), Then.STOP)
    why, then = _WHY.get(reason, (_CLOSED, Then.LATER))  # type: ignore[call-overload]
    error = not_connected(why if told is None else f"{why}: {told}")
    wait = 0.0
    if why == _CLOSED and told is not None and told.retry_after is not None:
        wait = told.retry_after.total_seconds()
    return Failure(error, then, wait)


async def open_socket(auth: Auth, refused: Token | None) -> Socket:
    """Connect, and wait until the server lets it in. It fails with a `Failure`.

    `refused` is a token that the server does not take any more.
    """
    try:
        token = await auth.token(refused)
        try:
            return await _enter(auth, token)
        except Failure as failed:
            is_refused = failed.then is Then.WITH_ANOTHER_TOKEN
            if not is_refused and not is_of_the_token(failed.error):
                raise
        return await _enter(auth, await auth.token(token))
    except Error as error:
        raise failure(error) from error


async def _enter(auth: Auth, token: Token) -> Socket:
    server = auth.http.server
    reader, writer = await open_stream(server, auth.http.tls)
    scheme = "ws" if server.is_plain else "wss"
    socket = Socket(reader, writer, f"{scheme}://{server.host}{_PATH}", token)
    try:
        await socket.begin()
    except BaseException:
        socket.close()
        raise
    return socket


def _refused(error: Exception) -> Error:
    if isinstance(error, InvalidStatus):
        status = error.response.status_code
        return not_understood(f"HTTP {status} instead of a live connection")
    return not_connected(error)


class Socket:
    """A connection that the server let in."""

    def __init__(
        self, reader: StreamReader, writer: StreamWriter, url: str, token: Token
    ) -> None:
        self.token = token
        """The last access token that the server has of this connection."""
        self.last_publish = 0
        """The number of the last thing that the driver published and is stored."""
        self._reader = reader
        self._writer = writer
        self._protocol = ClientProtocol(
            parse_uri(url), max_size=_MAX_MESSAGE, logger=_NO_LOG
        )
        self._loop = asyncio.get_running_loop()
        self._max_message = 0
        self._parts: list[bytes] = []
        """The frames of a message that is not whole."""
        self._messages: list[bytes | Failure] = []
        """What arrived and is not read, the last first, and how it ended."""
        self._silence = CONNECTING
        self._heard = self._loop.time()
        self._is_last_chance = False
        self._failed: Error | None = None
        self._watch = self._loop.call_later(CONNECTING, self._look)
        self._stuck: asyncio.Task[None] | None = None

    async def begin(self) -> None:
        """Say who the program is, and wait for the answer."""
        self._protocol.send_request(self._protocol.connect())
        self._flush()
        while self._protocol.state is State.CONNECTING:
            await self._arrive()
            if (error := self._protocol.handshake_exc) is not None:
                raise failure(_refused(error)) from error
        hello = wire.Hello(
            protocol=_PROTOCOL,
            client=CLIENT,
            client_version=__version__,
            access_token=self.token.secret,
        )
        self.send(wire.ClientMessage(hello=hello).encode())
        while (welcome := (await self.next()).welcome) is None:
            LOG.debug("the server said something before it let the program in")
        self.last_publish = welcome.last_publish or 0
        limits = welcome.limits or wire.ConnectionLimits()
        interval = limits.ping_interval_ms / 1000 or _PING_INTERVAL
        self._silence = interval * _MISSED_PINGS
        self._watch.cancel()
        self._look()
        self._max_message = limits.max_message_bytes
        LOG.info("connected to the server, server_version: %s", welcome.server_version)

    def send(self, message: bytes) -> None:
        """Send a message. When the connection has failed, `next` says so."""
        if self._max_message and len(message) > self._max_message:
            text = (
                f"the request has {len(message)} bytes, and the server takes "
                f"{self._max_message} at most"
            )
            raise InvalidError(text)
        if self._failed is None and not self._writer.is_closing():
            self._protocol.send_binary(message)
            self._flush()

    def _flush(self) -> None:
        for data in self._protocol.data_to_send():
            if data:
                self._writer.write(data)
            elif self._writer.can_write_eof():
                self._writer.write_eof()
        if self._stuck is None and self._writer.transport.get_write_buffer_size():
            self._stuck = self._loop.create_task(self._drain())

    async def _drain(self) -> None:
        """Look at whether the server takes what is sent."""
        try:
            await asyncio.wait_for(self._writer.drain(), _STUCK)
        except asyncio.TimeoutError:
            self._fail("the server takes nothing of what is sent")
        except OSError as error:
            LOG.debug("it could not be sent, error: %s", error)
        finally:
            self._stuck = None

    def _look(self) -> None:
        """Look at whether the server says something."""
        left = self._heard + self._silence - self._loop.time()
        if left > 0:
            self._is_last_chance = False
            self._watch = self._loop.call_later(left, self._look)
        elif not self._is_last_chance:
            self._is_last_chance = True
            self._watch = self._loop.call_later(_LAST_CHANCE, self._look)
        else:
            self._fail("the server has said nothing for too long")

    def _fail(self, why: str) -> None:
        self._failed = not_connected(why)
        self._writer.transport.abort()

    async def _arrive(self) -> None:
        """Wait until something arrives, and take the messages that are whole."""
        try:
            data = await self._reader.read(_PART)
        except OSError as error:
            raise failure(self._failed or not_connected(error)) from error
        if data:
            self._heard = self._loop.time()
            self._protocol.receive_data(data)
        else:
            self._protocol.receive_eof()
        if not self._writer.is_closing():
            self._flush()
        messages = self._whole()
        broken = self._protocol.parser_exc
        if data and broken is not None:
            messages.append(failure(not_connected(broken)))
        elif not data and self._protocol.handshake_exc is None:
            messages.append(failure(self._failed or not_connected(_CLOSED)))
        messages.reverse()
        self._messages = messages

    def _whole(self) -> list[bytes | Failure]:
        """Give the messages that are whole, and how the server said goodbye."""
        messages: list[bytes | Failure] = []
        for one in self._protocol.events_received():
            if not isinstance(one, Frame):
                continue
            if one.opcode is Opcode.CLOSE:
                code = int.from_bytes(one.data[:2], "big")
                messages.append(closed(max(0, code - _CLOSE_CODES)))
            elif one.opcode in _BINARY:
                self._parts.append(bytes(one.data))
                if one.fin:
                    messages.append(b"".join(self._parts))
                    self._parts.clear()
        return messages

    async def next(self) -> wire.ServerMessage:
        """Wait for the next message. It fails with a `Failure`, once and for all."""
        while True:
            while self._messages:
                one = self._messages.pop()
                if isinstance(one, Failure):
                    raise one
                if (message := self._read(one)) is not None:
                    return message
            await self._arrive()

    def _read(self, data: bytes) -> wire.ServerMessage | None:
        """Read a message, unless it is only of the connection."""
        try:
            message = wire.ServerMessage.decode(data)
        except DecodeError as error:
            raise failure(not_understood(error)) from error
        if message.ping is not None:
            self.send(_PONG)
            return None
        if (goodbye := message.goodbye) is not None:
            raise closed(goodbye.reason, goodbye.error)
        return message

    def close(self) -> None:
        """Close it. What was sent before still leaves."""
        self._watch.cancel()
        if self._stuck is not None:
            self._stuck.cancel()
        if self._failed is None and not self._writer.is_closing():
            if self._protocol.state is State.OPEN:
                try:
                    self._protocol.send_close(1000)
                    self._flush()
                except Exception as error:  # noqa: BLE001
                    LOG.debug("it could not say goodbye, error: %s", error)
            self._writer.close()
            self._loop.call_later(CONNECTING, self._writer.transport.abort)
