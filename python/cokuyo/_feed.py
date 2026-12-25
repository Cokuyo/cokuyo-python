"""What is followed: the SDK adds its news in its thread, and the program takes them."""

from __future__ import annotations

import math
import threading
import time
from typing import TYPE_CHECKING, Generic, TypeVar

from cokuyo._engine import WAIT
from cokuyo._errors import (
    Error,
    InvalidError,
    ServerError,
    VariablesError,
    again,
    not_understood,
    read_error,
    server_error,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from cokuyo import _protocol as wire
    from cokuyo._live import Live
    from cokuyo._values import Variable

N = TypeVar("N")

# How many items one request has at most.
MAX_ITEMS = 10_000

# How many bytes of paths go in one request: the messages of the server have a limit.
_MAX_PATHS = 1024 * 1024

# What can be waited for at most, in seconds: about ten years.
FAR = 3e8


def seconds(given: float | None, default: float) -> float:
    """Read how many seconds a program is willing to wait."""
    if given is None:
        return default
    if math.isnan(given) or given < 0 or math.isinf(given):
        message = f"{given} is not a number of seconds to wait"
        raise InvalidError(message)
    return min(float(given), FAR)


class Names:
    """What a request names, by id or by path, and where each one was."""

    def __init__(self) -> None:
        self.ids: list[int] = []
        self.paths: list[str] = []
        self._with_id: list[int] = []
        self._with_path: list[int] = []
        self._bytes = 0

    def add(self, position: int, name: Variable, known: int | None = None) -> None:
        """Add one, by its id when it is known."""
        if known is None and isinstance(name, int):
            known = name
        if known is not None:
            self.ids.append(known)
            self._with_id.append(position)
        else:
            self._bytes += len(str(name))
            self.paths.append(str(name))
            self._with_path.append(position)

    def is_full(self) -> bool:
        """Whether the rest has to go in another request."""
        count = len(self.ids) + len(self.paths)
        return count >= MAX_ITEMS or self._bytes >= _MAX_PATHS

    def positions(self) -> list[int]:
        """Give where each one was, in the order of the answers."""
        return self._with_id + self._with_path


def each(
    asked: list[int], results: list[wire.VariableResult]
) -> Iterable[tuple[int, wire.CurrentValue | ServerError]]:
    """Give the answer of each variable that was asked for."""
    if len(asked) != len(results):
        why = "some variables have no answer"
        raise not_understood(why)
    found: list[tuple[int, wire.CurrentValue | ServerError]] = []
    for position, result in zip(asked, results, strict=True):
        if result.current is not None:
            found.append((position, result.current))
        elif result.error is not None:
            found.append((position, read_error(result.error)))
        else:
            why = "a variable has no answer"
            raise not_understood(why)
    return found


def variables_error(
    refused: list[tuple[Variable, ServerError]], what: str
) -> VariablesError:
    """Say that some variables cannot be `what`, and why."""
    name, error = refused[0]
    count = "a variable" if len(refused) == 1 else f"{len(refused)} variables"
    shown = f"variable {name}" if isinstance(name, int) else name
    return VariablesError(f"{count} cannot be {what}: {shown}: {error}", tuple(refused))


def removed() -> ServerError:
    """Say that a variable does not exist any more."""
    return server_error("NOT_FOUND", "it was removed")


class Followed(Generic[N]):
    """Something followed, which outlives each connection.

    The methods of the first group are called in the thread of the SDK, and the others
    in those of the program.
    """

    def __init__(self, live: Live) -> None:
        self._live = live
        self._news = threading.Condition()
        """It is locked while the news change."""
        self._end: Error | None = None
        self.is_closed = False

    def subscribe(self, number: int) -> wire.Request:
        """Ask for it, with the number that it has in this connection."""
        raise NotImplementedError

    def more(self, number: int) -> wire.Request | None:
        """Ask for the rest, when it is too much for one request."""
        del number
        return None

    def answered(self, reply: wire.Reply) -> None:
        """Take the answer to one of those requests."""
        raise NotImplementedError

    def opened(self) -> None:
        """Everything was answered. It fails when it cannot be followed."""

    def receive(self, message: wire.ServerMessage) -> None:
        """Take what the server says of it."""
        raise NotImplementedError

    def is_full(self) -> bool:
        """Whether the program has too much to take."""
        return False

    def lost(self) -> None:
        """Know that the connection is lost, or that the server closed it."""

    def end(self, why: Error) -> None:
        """Give nothing more, once the program takes what there is."""
        self.lost()
        with self._news:
            if self._end is None:
                self._end = why
            self._news.notify_all()

    def _take(self) -> N | None:
        """Give the next news, if there are any. The news are locked."""
        raise NotImplementedError

    def next(self, timeout: float | None) -> N | None:
        """Wait for the next news. ``None`` when there are none, or it is closed."""
        self._live.engine.check()
        until = None
        with self._news:
            while not self.is_closed:
                if (news := self._take()) is not None:
                    return news
                if self._end is not None:
                    raise again(self._end)
                wait = WAIT
                if timeout is not None:
                    if until is None:
                        until = time.monotonic() + seconds(timeout, 0)
                    left = until - time.monotonic()
                    if left <= 0:
                        return None
                    wait = left if WAIT is None else min(WAIT, left)
                self._news.wait(wait)
        return None

    def close(self) -> None:
        """Give nothing more, also to who waits in another thread."""
        engine = self._live.engine
        if self.is_closed or not engine.is_here:
            return
        self.is_closed = True
        # Its lock may be taken by this same thread, when the program drops it.
        engine.tell(self._leave)

    def _leave(self) -> None:
        with self._news:
            self._news.notify_all()
        self._live.unfollow(self)
