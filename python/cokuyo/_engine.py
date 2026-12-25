"""The thread where the SDK works, and how a program waits for it."""

from __future__ import annotations

import asyncio
import atexit
import concurrent.futures
import logging
import os
import socket
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, TypeVar

from cokuyo._errors import ClosedError, InvalidError

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

T = TypeVar("T")

LOG = logging.getLogger("cokuyo")

IS_WINDOWS = sys.platform == "win32"

# There, Ctrl+C does not end the wait for a lock, so it is a chain of short ones.
WAIT = 0.1 if IS_WINDOWS else None

# How long Python waits at the end for the connections to be closed.
_ENDING = 1.0

if sys.platform == "win32":
    _Loop = asyncio.ProactorEventLoop
else:
    _Loop = asyncio.SelectorEventLoop


def _best_clock() -> Callable[[], float]:
    """Give a clock that nobody changes, and that goes on while the machine sleeps."""
    # In Linux, the one of `time.monotonic` stops. In macOS, only this one does not.
    for system, name in (("linux", "CLOCK_BOOTTIME"), ("darwin", "CLOCK_MONOTONIC")):
        if sys.platform == system and (clock := getattr(time, name, None)) is not None:
            return lambda: time.clock_gettime(clock)
    return time.monotonic


now = _best_clock()


class _EngineLoop(_Loop):
    """A loop that finds the addresses of a name in threads that nobody waits for.

    Those of asyncio make Python wait at its end, and cannot be used after it begins.
    """

    async def getaddrinfo(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        done = self.create_future()

        def finish(found: object, error: Exception | None) -> None:
            if done.done():
                return
            if error is None:
                done.set_result(found)
            else:
                done.set_exception(error)

        def find() -> None:
            found: object = None
            failed = None
            try:
                found = socket.getaddrinfo(*args, **kwargs)
            except Exception as error:  # noqa: BLE001
                failed = error
            try:
                self.call_soon_threadsafe(finish, found, failed)
            except RuntimeError:
                # The loop has ended, and nobody waits.
                return

        threading.Thread(target=find, name="cokuyo-names", daemon=True).start()
        return await done


class Engine:
    """The thread of this process where every client works."""

    def __init__(self) -> None:
        self.is_here = True
        """Whether it is of this process, and not of the one that forked it."""
        self.is_over = False
        self.loop = _EngineLoop()
        self.loop.set_exception_handler(self._failed)
        self._endings: set[Callable[[], None]] = set()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._thread = threading.Thread(target=self._run, name="cokuyo", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _failed(self, _: object, context: dict[str, Any]) -> None:
        # At the end, what was left halfway is not a failure.
        if not self.is_over and self.is_here:
            LOG.error("%s", context.get("message"), exc_info=context.get("exception"))

    def check(self) -> None:
        """Refuse to work where it cannot."""
        if not self.is_here:
            message = (
                "it belongs to the process that this one forked: connect again here"
            )
            raise ClosedError(message)
        if threading.get_ident() == self._thread.ident:
            message = "a handler of the logs of the SDK cannot use it"
            raise InvalidError(message)
        if self.is_over:
            if threading.current_thread().daemon:
                # Python is ending, and does not wait for this thread.
                threading.Event().wait()
            message = "Python is ending"
            raise ClosedError(message)

    def wait(self, action: Coroutine[Any, Any, T]) -> T:
        """Do something in the thread, and wait until it is done."""
        try:
            self.check()
        except BaseException:
            action.close()
            raise
        done = asyncio.run_coroutine_threadsafe(action, self.loop)
        try:
            while not concurrent.futures.wait([done], WAIT).done:
                pass
            return done.result()
        except concurrent.futures.CancelledError:
            message = "the client is closed"
            raise ClosedError(message) from None
        finally:
            # With Ctrl+C, nobody waits for it any more.
            done.cancel()

    def tell(self, action: Callable[..., None], *args: object) -> None:
        """Do something in the thread, without waiting. It never fails."""
        if self.is_here and not self.is_over:
            try:
                self.loop.call_soon_threadsafe(action, *args)
            except RuntimeError:
                LOG.debug("the thread has ended")

    def start(self, action: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        """Begin something in the thread, from there, and keep it until it is done."""
        task = self.loop.create_task(action)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def at_end(self, close: Callable[[], None]) -> Callable[[], None]:
        """Call something when Python ends, unless what it gives is called before."""
        self._endings.add(close)
        return lambda: self._endings.discard(close)

    def end(self) -> None:
        """Close every connection, because Python is ending."""
        if not self.is_here or self.is_over:
            return

        async def close() -> None:
            for one in tuple(self._endings):
                one()
            if self._tasks:
                await asyncio.wait(self._tasks, timeout=_ENDING / 2)
            self.loop.stop()

        asyncio.run_coroutine_threadsafe(close(), self.loop)
        self.is_over = True
        self._thread.join(_ENDING)


class _Current:
    """The engine of this process, which begins with the first client."""

    def __init__(self) -> None:
        self.engine: Engine | None = None
        self.lock = threading.Lock()
        # What was of the parent is kept, since whatever is done with it can fail.
        self.of_parents: list[Engine] = []

    def get(self) -> Engine:
        with self.lock:
            if self.engine is None:
                self.engine = Engine()
            return self.engine

    def forked(self) -> None:
        self.lock = threading.Lock()
        if self.engine is not None:
            self.engine.is_here = False
            self.of_parents.append(self.engine)
            self.engine = None

    def end(self) -> None:
        if self.engine is not None:
            self.engine.end()


_CURRENT = _Current()

engine = _CURRENT.get

if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_CURRENT.forked)

# What the program registers later is called before, so it may still use its clients.
atexit.register(_CURRENT.end)
