"""What the program of an External driver publishes.

It is numbered one by one, so that nothing is stored twice.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from cokuyo import _protocol as wire
from cokuyo._engine import LOG, now
from cokuyo._errors import Error, InvalidError, ServerError, again, write_unknown
from cokuyo._wire import double, varint

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from cokuyo._values import Data

# How many wait for an answer at the same time. The server does not read more than 64.
_MAX_SENT = 40

# How long to wait, in seconds, before publishing again what the server could not store.
_AGAIN = 1.0

# How many readings one message has at most.
MAX_READINGS = 10_000

_LARGEST = (1 << 63) - 1


def readings(
    values: Iterable[tuple[int, Data | None]], time_us: int, quality: tuple[int, int]
) -> list[bytes]:
    """Give some readings as they go in a message.

    Those without data only change the quality. A driver may give many thousands each
    second, so this does not go through the classes of the protocol.
    """
    when, how, why = varint(time_us), varint(quality[0]), varint(quality[1])
    after_data = b"\x10" + when + b"\x18" + how
    alone = b"\x08" + when + b"\x10" + how
    if quality[1]:
        after_data += b"\x20" + why
        alone += b"\x18" + why
    alone = b"\x1a" + varint(len(alone)) + alone
    parts = []
    for variable, data in values:
        kind = type(data)
        if kind is float:
            value = b"\x0a\x09\x11" + double(data) + after_data
        elif kind is bool:
            value = (b"\x0a\x02\x18\x01" if data else b"\x0a\x02\x18\x00") + after_data
        elif data is None:
            reading = b"\x08" + varint(variable) + alone
            parts.append(b"\x12" + varint(len(reading)) + reading)
            continue
        else:
            sent = encode_data(data)
            value = b"\x0a" + varint(len(sent)) + sent + after_data
        reading = b"\x08" + varint(variable) + b"\x12" + varint(len(value)) + value
        parts.append(b"\x12" + varint(len(reading)) + reading)
    return parts


def encode_data(data: Data) -> bytes:
    """Give the data of a value, as the protocol does."""
    return wire_data(data).encode()


def wire_data(data: Data) -> wire.Data:
    """Give the data of a value to the protocol."""
    if isinstance(data, bool):
        return wire.Data(bool_value=data)
    if isinstance(data, int):
        if not -_LARGEST - 1 <= data <= _LARGEST:
            message = "an integer has 64 bits at most"
            raise OverflowError(message)
        return wire.Data(int_value=int(data))
    if isinstance(data, float):
        return wire.Data(float_value=float(data))
    return wire.Data(text_value=str(data))


def message(number: int, item: Item) -> bytes:
    """Give the message that publishes something."""
    of_driver = b"".join(item.readings)
    parts = [b"\x08", varint(number)]
    if item.is_late:
        parts.append(b"\x10\x01")
    # The integration is left out: it is the one of the driver.
    parts += (b"\x1a", varint(len(of_driver)), of_driver)
    publish = b"".join(parts)
    return b"\x22" + varint(len(publish)) + publish


@dataclass(slots=True, eq=False)
class Item:
    """Something to publish."""

    readings: list[bytes]
    variables: list[int]
    """The variable of each reading, or none for what never changes a quality."""
    quality: tuple[int, int]
    """The quality of all of them, and its reason."""
    is_late: bool = False
    done: asyncio.Future[list[int]] | None = None
    """Who waits for it. It gives the variables that no longer exist. The SDK gives
    back the qualities without anybody waiting."""
    until: float = 0.0
    """When whoever waits stops doing it."""
    number: int | None = None
    """The one it was sent with in this connection or, until another opens, in the last
    one."""
    refused: Error | None = field(default=None)
    """Why the server could not store it yet."""

    def is_given_up(self) -> bool:
        """Whether nobody waits for it any more."""
        return self.done is not None and self.done.done()

    def finish(self, unknown: list[int] | Error) -> None:
        """Tell whoever waits."""
        if self.done is None or self.done.done():
            return
        if isinstance(unknown, Error):
            self.done.set_exception(again(unknown))
        else:
            self.done.set_result(unknown)

    def give_up(self, why: Error) -> None:
        """Say that it will not be sent again, and why."""
        self.finish(write_unknown() if self.number is not None else self.refused or why)


class Publisher:
    """Keeps in order what a driver publishes, through all the connections."""

    def __init__(self, changed: Callable[[], None]) -> None:
        self._changed = changed
        """Called when there may be something to send."""
        self._to_send: deque[Item] = deque()
        self._sent: deque[Item] = deque()
        self._void = 0
        """How many of those that were sent the server will refuse, because one before
        them was."""
        self._next = 1
        self._pause: asyncio.TimerHandle | None = None
        """Nothing is sent until it ends."""
        self._given: dict[int, tuple[int, int]] = {}
        """The quality that this program gave to each variable, which the server
        changes when the connection is lost."""

    @property
    def in_flight(self) -> int:
        """How many have no answer yet."""
        return len(self._sent) + self._void

    def add(self, item: Item) -> None:
        """Take something to publish."""
        self._to_send.append(item)

    def late(self, item: Item, why: Error) -> None:
        """Stop waiting for something."""
        if item in self._sent:
            # Its answer is still to come.
            item.finish(write_unknown())
        else:
            item.give_up(why)

    def opened(self, last: int) -> None:
        """Begin with a new connection, whose server has stored up to `last`."""
        self._next = last + 1
        waiting, self._to_send = self._to_send, deque()
        for item in waiting:
            if item.number is not None and item.number <= last:
                self._stored(item, [])
            else:
                item.number = None
                self._to_send.append(item)
        self._restore()

    def _restore(self) -> None:
        by_quality: dict[tuple[int, int], list[int]] = {}
        for variable, quality in self._given.items():
            by_quality.setdefault(quality, []).append(variable)
        time_us = time.time_ns() // 1000
        for quality, variables in by_quality.items():
            for at in range(0, len(variables), MAX_READINGS):
                some = variables[at : at + MAX_READINGS]
                parts = readings(((one, None) for one in some), time_us, quality)
                self._to_send.appendleft(Item(parts, some, quality))

    def lost(self) -> None:
        """Keep what may have to be sent again."""
        waiting = [*self._sent, *self._to_send]
        self._sent.clear()
        # The one that opens has its own of the SDK.
        self._to_send = deque(
            item
            for item in waiting
            if item.done is not None
            and (item.number is not None or not item.is_given_up())
        )
        self._void = 0
        if self._pause is not None:
            self._pause.cancel()
            self._pause = None

    def send(self, room: int, send: Callable[[bytes], None], why: Error) -> None:
        """Send what waits, as far as there is room."""
        if self._void or self._pause is not None:
            return
        room = min(room, _MAX_SENT - len(self._sent))
        while room > 0 and self._to_send:
            item = self._to_send.popleft()
            if item.done is not None and item.until <= now():
                item.give_up(why)
            if item.is_given_up():
                continue
            try:
                send(message(self._next, item))
            except InvalidError as error:
                item.finish(error)
                continue
            item.number = self._next
            self._next += 1
            self._sent.append(item)
            room -= 1

    def answered(self, number: int, answer: list[int] | Error) -> None:
        """Take the answer to one that was sent."""
        item = next((item for item in self._sent if item.number == number), None)
        if item is None:
            self._void = max(0, self._void - 1)
            return
        if not isinstance(answer, Error):
            self._sent.remove(item)
            self._stored(item, answer)
            return
        # The server refuses those after it too, so they are sent again.
        repeated: deque[Item] = deque()
        while self._sent and (not repeated or repeated[0] is not item):
            repeated.appendleft(self._sent.pop())
        self._void += len(repeated) - 1
        self._next = number
        for one in repeated:
            one.number = None
        if isinstance(answer, ServerError) and answer.is_retryable:
            after = answer.retry_after
            wait = _AGAIN if after is None else after.total_seconds()
            self._pause = asyncio.get_running_loop().call_later(wait, self._go_on)
            LOG.debug("the server could not store what was published: %s", answer)
            for one in repeated:
                one.refused = answer
        elif not self._is_kept(repeated[0], answer):
            repeated.popleft()
        self._to_send.extendleft(reversed(repeated))

    def _go_on(self) -> None:
        self._pause = None
        self._changed()

    def _stored(self, item: Item, unknown: list[int]) -> None:
        if not item.is_late:
            self._given.update(dict.fromkeys(item.variables, item.quality))
        for variable in unknown:
            self._given.pop(variable, None)
        item.finish(unknown)

    def _is_kept(self, item: Item, error: Error) -> bool:
        """Tell why something was refused, unless the SDK insists without a part."""
        variable = None
        if isinstance(error, ServerError) and isinstance(error.target, int):
            variable = error.target
            if error.code == "PERMISSION_DENIED":
                self._given.pop(variable, None)
        if item.done is not None:
            item.finish(error)
            return False
        if variable in item.variables:
            at = item.variables.index(variable)
            del item.variables[at], item.readings[at]
            return bool(item.variables)
        LOG.warning(
            "some variables stay as they were without this program, error: %s", error
        )
        return False

    def stop(self, why: Error) -> None:
        """Send nothing more."""
        self.lost()
        for item in self._to_send:
            item.give_up(why)
        self._to_send.clear()
