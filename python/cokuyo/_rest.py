"""The request channel: one answer for each request, over HTTP."""

from __future__ import annotations

import asyncio
import ipaddress
import ssl
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, TypeVar
from urllib.parse import urlencode, urlsplit

from cokuyo import _protocol as wire
from cokuyo._errors import (
    Error,
    InvalidError,
    no_answer,
    not_connected,
    not_understood,
    read_error,
)
from cokuyo._tls import Tls, anyone, untrusted
from cokuyo._version import __version__
from cokuyo._wire import DecodeError, Message

if TYPE_CHECKING:
    from asyncio import StreamReader, StreamWriter
    from collections.abc import Awaitable

T = TypeVar("T")
A = TypeVar("A", bound=Message)

PROTOBUF = "application/x-protobuf"

# How long to wait for a connection.
CONNECTING = 10.0

# How long the server may say nothing while an answer is awaited.
SILENCE = 60.0

# How long to wait for an address before the next one of the same name.
_NEXT_ADDRESS = 0.25

_PART = 256 * 1024

_OK = range(200, 300)
_EARLY = range(100, 200)


class Server:
    """The address of a server."""

    def __init__(self, address: str) -> None:
        try:
            url = urlsplit(address if "://" in address else f"https://{address}")
            host, port = url.hostname or "", url.port
        except ValueError as error:
            raise _wrong(address, f"is wrong: {error}") from error
        if not host or any(letter.isspace() for letter in address):
            raise _wrong(address, "has no name" if not host else "has a space")
        if url.scheme == "http":
            if host not in {"localhost", "127.0.0.1", "::1"}:
                why = "must be https, so that nobody on the way reads the token"
                raise _wrong(address, why)
        elif url.scheme != "https":
            raise _wrong(address, "must be https")
        rest = url.path.removeprefix("/") + url.query + url.fragment
        if rest or "@" in url.netloc or address.endswith(("?", "#")):
            why = "must have only the name of the server, and its port"
            raise _wrong(address, why)
        self.is_plain = url.scheme == "http"
        self.name = host
        """Its name, or its network address."""
        self.port = port or (80 if self.is_plain else 443)
        shown = f"[{host}]" if ":" in host else host
        self.host = f"{shown}:{port}" if port else shown
        """What goes in a URL."""


def _wrong(address: str, why: str) -> InvalidError:
    return InvalidError(f'the address "{address}" {why}')


async def open_stream(server: Server, tls: Tls) -> tuple[StreamReader, StreamWriter]:
    """Connect to a server that is trusted."""
    try:
        return await asyncio.wait_for(_open(server, tls), CONNECTING)
    except asyncio.TimeoutError:
        why = "the connection took too long"
        raise not_connected(why) from None
    except (OSError, EOFError) as error:
        raise not_connected(error) from error


async def _open(server: Server, tls: Tls) -> tuple[StreamReader, StreamWriter]:
    try:
        reader, writer = await _connect(
            server, None if server.is_plain else tls.context
        )
    except ssl.SSLCertVerificationError as error:
        # Nothing is said to it: only its key is asked for, to show it.
        _, writer = await _connect(server, anyone())
        certificate = _certificate(writer)
        writer.close()
        if certificate is None:
            raise
        raise untrusted(certificate) from error
    if not server.is_plain:
        try:
            tls.check(_certificate(writer))
        except Error:
            writer.close()
            raise
    return reader, writer


async def _connect(
    server: Server, context: ssl.SSLContext | None
) -> tuple[StreamReader, StreamWriter]:
    try:
        ipaddress.ip_address(server.name)
        delay = None
    except ValueError:
        delay = _NEXT_ADDRESS
    return await asyncio.open_connection(
        server.name,
        server.port,
        ssl=context,
        limit=_PART,
        happy_eyeballs_delay=delay,
    )


def _certificate(writer: StreamWriter) -> bytes | None:
    connection = writer.get_extra_info("ssl_object")
    certificate: bytes | None = connection.getpeercert(binary_form=True)
    return certificate


class Response:
    """An answer whose body arrives."""

    def __init__(self, reader: StreamReader, writer: StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._left: int | None = 0
        """How many bytes are left of the part that arrives, or ``None`` when it ends
        with the connection."""
        self._is_chunked = False
        self._is_over = False
        self.status = 0
        self.headers: dict[str, str] = {}

    @property
    def kind(self) -> str:
        """The type of what it has."""
        return self.headers.get("content-type", "")

    @property
    def server_time(self) -> float | None:
        """The clock of the server when it answered."""
        try:
            return parsedate_to_datetime(self.headers["date"]).timestamp()
        except (KeyError, TypeError, ValueError):
            return None

    async def begin(self) -> None:
        """Read what goes before the body."""
        while self.status in {0, *_EARLY}:
            head = await _within(self._reader.readuntil(b"\r\n\r\n"))
            first, *lines = head[:-4].decode("latin-1").split("\r\n")
            version, _, rest = first.partition(" ")
            if not version.startswith("HTTP/1.") or not rest[:3].isdigit():
                why = "it is not HTTP"
                raise not_understood(why)
            self.status = int(rest[:3])
        for line in lines:
            name, _, value = line.partition(":")
            self.headers[name.strip().lower()] = value.strip()
        self._is_chunked = "chunked" in self.headers.get("transfer-encoding", "")
        length = self.headers.get("content-length")
        if self._is_chunked:
            return
        if length is None:
            self._left = None
        elif length.isdigit():
            self._left = int(length)
            self._is_over = self._left == 0
        else:
            why = "the length of the answer is not a number"
            raise not_understood(why)

    async def next(self) -> bytes | None:
        """Give the next part of the body, or ``None`` at the end."""
        if self._is_over:
            return None
        if self._is_chunked and not self._left:
            await self._next_chunk()
            if self._is_over:
                return None
        size = _PART if self._left is None else min(_PART, self._left)
        part = await _within(self._reader.read(size))
        if self._left is None:
            self._is_over = not part
            return part or None
        if not part:
            raise EOFError
        self._left -= len(part)
        if self._left == 0:
            if self._is_chunked:
                await _within(self._reader.readexactly(2))
            else:
                self._is_over = True
        return part

    async def _next_chunk(self) -> None:
        line = await _within(self._reader.readuntil(b"\r\n"))
        try:
            self._left = int(line.partition(b";")[0], 16)
        except ValueError:
            why = "a part of the answer has no size"
            raise not_understood(why) from None
        if self._left == 0:
            while await _within(self._reader.readuntil(b"\r\n")) != b"\r\n":
                pass
            self._is_over = True

    async def body(self) -> bytes:
        """Give the whole body."""
        parts = []
        while (part := await self.next()) is not None:
            parts.append(part)
        return b"".join(parts)

    def close(self) -> None:
        """Forget it, also when it is not whole."""
        self._writer.close()


async def _within(read: Awaitable[T]) -> T:
    return await asyncio.wait_for(read, SILENCE)


def _failed(error: Exception) -> Error:
    """Say why a request had no answer, or not a whole one."""
    if isinstance(error, asyncio.TimeoutError):
        return no_answer()
    if isinstance(error, asyncio.LimitOverrunError):
        return not_understood("a line of it is too long")
    if isinstance(error, EOFError):
        return not_connected("the server closed the connection before the end")
    return not_connected(error)


FAILURES = (OSError, EOFError, asyncio.TimeoutError, asyncio.LimitOverrunError)


class File:
    """A file that arrives."""

    def __init__(self, response: Response) -> None:
        self._response = response

    async def next(self) -> bytes | None:
        """Give its next part, or ``None`` at the end."""
        try:
            return await self._response.next()
        except FAILURES as error:
            raise _failed(error) from error

    def close(self) -> None:
        """Stop the download."""
        self._response.close()


class Http:
    """Sends requests to one server."""

    def __init__(self, server: Server, tls: Tls) -> None:
        self.server = server
        self.tls = tls

    async def _start(self, request: Message, token: str | None) -> Response:
        """Send a request, and wait until its answer starts."""
        method: str = getattr(request, "METHOD", "")
        path: str = getattr(request, "PATH", "")
        if method == "GET" and (query := _query(request)):
            path = f"{path}?{urlencode(query)}"
        body = request.encode() if method == "POST" else b""
        lines = [
            f"{method} {path} HTTP/1.1",
            f"Host: {self.server.host}",
            f"User-Agent: cokuyo-python/{__version__}",
            f"Accept: {PROTOBUF}",
            "Connection: close",
        ]
        if token is not None:
            lines.append(f"Authorization: Bearer {token}")
        if method == "POST":
            lines += [f"Content-Type: {PROTOBUF}", f"Content-Length: {len(body)}"]
        # Nobody can add a line with a token that has more than one.
        head = "\r\n".join(line.replace("\r", "").replace("\n", "") for line in lines)
        reader, writer = await open_stream(self.server, self.tls)
        response = Response(reader, writer)
        try:
            writer.write(head.encode() + b"\r\n\r\n" + body)
            await response.begin()
            if response.status in _OK:
                return response
            content = await response.body()
        except FAILURES as error:
            response.close()
            raise _failed(error) from error
        except BaseException:
            response.close()
            raise
        response.close()
        if response.kind.startswith(PROTOBUF):
            try:
                raise read_error(wire.Error.decode(content))
            except DecodeError:
                pass
        why = f"HTTP {response.status}, without an error of Cokuyo"
        raise not_understood(why)

    async def send(
        self, request: Message, answer: type[A], token: str | None
    ) -> tuple[A, float | None]:
        """Ask something. It gives the clock of the server too."""
        response = await self._start(request, token)
        try:
            body = await response.body()
        except FAILURES as error:
            raise _failed(error) from error
        finally:
            response.close()
        if not response.kind.startswith(PROTOBUF):
            why = f'it is of the type "{response.kind}", and not a message of Cokuyo'
            raise not_understood(why)
        try:
            return answer.decode(body), response.server_time
        except DecodeError as error:
            raise not_understood(error) from error

    async def download(self, request: Message, token: str | None) -> File:
        """Ask for a file."""
        response = await self._start(request, token)
        # The page of something on the way that is not the server.
        if response.kind.startswith(("text/html", PROTOBUF)):
            response.close()
            why = f'it is of the type "{response.kind}", and not a file'
            raise not_understood(why)
        return File(response)


def _query(request: Message) -> list[tuple[str, str]]:
    """Give what a request puts in its address: only the fields that it has."""
    query = []
    for name, enum, has_presence in getattr(request, "QUERY", ()):
        attribute = name if hasattr(request, name) else f"{name}_"
        value = getattr(request, attribute)
        if value is None or (not value and not has_presence):
            continue
        values = value if isinstance(value, list) else [value]
        query += [
            (name, str(one) if enum is None else enum(one).name) for one in values
        ]
    return query
