"""What variables had in the past."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, TypeAlias, TypeVar

from cokuyo._errors import ClosedError, InvalidError
from cokuyo._values import read_data, read_quality, read_time, read_value

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Coroutine, Iterator
    from types import TracebackType

    from typing_extensions import Self

    from cokuyo import _protocol as wire
    from cokuyo._core import Core
    from cokuyo._values import Data, Quality, Value

P = TypeVar("P")

Moment: TypeAlias = datetime | date | str
"""A moment of the history: a time with its time zone, a day of the plant, or a text
such as ``"2026-12-19T14:30:00Z"``. A text without the ``Z`` or its offset, as
``"2026-12-19T14:30"`` or ``"2026-12-19"``, is of the time zone of the plant."""


@dataclass(frozen=True, slots=True)
class HistoryInterval:
    """What a variable did in one interval.

    The first and the last one are whole, even if the range starts or ends inside
    them.
    """

    start: datetime
    """When it starts, in UTC."""
    end: datetime
    """When it ends, which is when the next one starts."""
    changes: int
    """How many values the variable took in it."""
    valued: timedelta
    """For how long it had a value that can be used: not a bad one."""
    good: timedelta
    """For how long its quality was good."""
    average: float | None
    """The average of a number over ``valued``, by how long it had each value, or the
    share of that time that a boolean was true."""
    min: Data | None
    """The lowest value of a number."""
    max: Data | None
    """The highest value of a number."""
    last: Data | None
    """The value at the end, or now."""
    quality: Quality
    """The quality at the end, or now."""
    reason: str | None
    """Why it is so, if the server knows."""


@dataclass(frozen=True, slots=True)
class HistorySeries:
    """What one variable did."""

    id: int
    """The id of the variable."""
    path: str
    """Its path now."""
    before: Value | None
    """The value that it had when the range starts, or the first that is known when
    its history starts later. Only with ``values``, and in the first page."""
    values: tuple[Value, ...]
    """The values that it took, in order. Each one holds until the next."""
    intervals: tuple[HistoryInterval, ...]
    """Or what it did in each interval in which it had some value, in order."""


@dataclass(frozen=True, slots=True)
class HistoryGap:
    """A time in which the server could not keep the history."""

    start: datetime
    """The last moment that is known before it."""
    end: datetime
    """The first one that is known after it."""


@dataclass(frozen=True, slots=True)
class Past:
    """What some variables did in a time range."""

    series: tuple[HistorySeries, ...]
    """One for each variable: first those named by id and then those named by path,
    each in the order of the program."""
    interval: str | None
    """How long each interval is, such as ``"15m"``, if there is any."""
    since: datetime | None
    """From when there is history as detailed as this one, when that is after the
    start of the range."""
    gaps: tuple[HistoryGap, ...]
    """The times in which the server could not keep the history. What the variables
    show in them is not to be trusted."""
    start: datetime
    """The first moment that was read, in UTC."""
    end: datetime
    """The moment after the last one."""
    time_zone: str
    """The time zone of the days, such as ``"America/Bogota"``."""


class Parts(Generic[P]):
    """What comes part by part, in a ``for``."""

    def __init__(
        self,
        core: Core,
        read: Callable[[], Coroutine[Any, Any, P | None]],
        leave: Callable[[], None] | None = None,
    ) -> None:
        self._core = core
        self._read = read
        """Gives the next part, or ``None`` after the last one."""
        self._leave = leave
        self._reading: asyncio.Task[Any] | None = None
        self._is_over = False
        self._is_closed = False
        self._one_at_a_time = threading.Lock()
        core.keep(self)

    def close(self) -> None:
        """Leave the rest. It may be called from another thread."""
        self._is_closed = True
        self._core.engine.tell(self._stop)

    def __del__(self) -> None:
        """Leave the rest, since nobody can ask for it."""
        if not self._is_over and hasattr(self, "_one_at_a_time"):
            self._core.engine.tell(_nothing if self._leave is None else self._leave)

    def _stop(self) -> None:
        if self._reading is not None:
            self._reading.cancel()
        if self._leave is not None:
            self._leave()

    async def _next(self) -> P | None:
        self._reading = asyncio.current_task()
        try:
            return None if self._is_closed else await self._read()
        finally:
            self._reading = None

    def __iter__(self) -> Iterator[P]:
        """Give the parts one by one."""
        return self

    def __next__(self) -> P:
        """Wait for the next part."""
        self._core.engine.check()
        with self._one_at_a_time:
            if self._is_over:
                raise StopIteration
            part = None
            try:
                part = self._core.engine.wait(self._next())
            except ClosedError:
                if not self._is_closed:
                    raise
            if part is not None:
                return part
            if self._is_closed:
                message = "it was closed before its end"
                raise ClosedError(message)
            self._is_over = True
        raise StopIteration

    def __enter__(self) -> Self:
        """Give this, which is closed at the end of the ``with``."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Leave the rest."""
        self.close()


class HistoryValues(Parts[Past]):
    """Every value of some variables, in pages.

    It comes from `Client.history_values`. A page may have no values of some
    variables.
    """


class HistoryFile(Parts[bytes]):
    """A file that is being downloaded.

    It comes from `Client.download_history` or `Client.download_events`.

    A ``for`` gives its parts, and ends with an error when the connection is lost
    before the end of the file.
    """

    def save(self, path: str | os.PathLike[str]) -> None:
        """Save it on the disk, under this path only once it is whole.

        Meanwhile, it is next to it, with ``.part`` at the end of its name.

        Raises:
            Error: When it could not be downloaded whole. There is no file then.

        """
        whole = Path(path)
        partial = whole.with_name(f"{whole.name}.part")
        try:
            with partial.open("wb") as disk:
                for part in self:
                    disk.write(part)
            partial.replace(whole)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise


def moment(moment: Moment) -> str:
    """Give a moment as the server takes it."""
    if isinstance(moment, str):
        return moment
    if isinstance(moment, datetime) and moment.utcoffset() is None:
        message = "a time needs its time zone; a text without one is of the plant"
        raise InvalidError(message)
    return moment.isoformat()


def _nothing() -> None:
    """Do nothing."""


def in_utc(micros: int) -> str:
    """Give a time of the protocol as a text."""
    return f"{read_time(micros):%Y-%m-%dT%H:%M:%S.%f}Z".rjust(27, "0")


def read_past(answer: wire.ReadHistoryResponse) -> Past:
    """Read the past as the server sends it."""
    return Past(
        series=tuple(_read_series(series) for series in answer.series),
        interval=answer.interval or None,
        since=None if answer.since_us is None else read_time(answer.since_us),
        gaps=tuple(
            HistoryGap(read_time(gap.from_us), read_time(gap.to_us))
            for gap in answer.gaps
        ),
        start=read_time(answer.from_us),
        end=read_time(answer.to_us),
        time_zone=answer.time_zone,
    )


def _read_series(series: wire.HistorySeries) -> HistorySeries:
    values = (read_value(value) for value in series.values)
    return HistorySeries(
        id=series.variable,
        path=series.path,
        before=read_value(series.before),
        values=tuple(value for value in values if value is not None),
        intervals=tuple(_read_interval(interval) for interval in series.intervals),
    )


def _read_interval(interval: wire.HistoryInterval) -> HistoryInterval:
    quality, reason = read_quality(interval.last_quality, interval.last_reason)
    return HistoryInterval(
        start=read_time(interval.start_us),
        end=read_time(interval.end_us),
        changes=interval.changes,
        valued=timedelta(microseconds=max(0, interval.valued_us)),
        good=timedelta(microseconds=max(0, interval.good_us)),
        average=interval.average,
        min=read_data(interval.min),
        max=read_data(interval.max),
        last=read_data(interval.last),
        quality=quality,
        reason=reason,
    )
