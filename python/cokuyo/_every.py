"""Every change of some variables, and the commands of a driver."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from cokuyo import _protocol as wire
from cokuyo._engine import LOG
from cokuyo._errors import InvalidError, ServerError, another_answer
from cokuyo._feed import MAX_ITEMS, Followed, Names, each, removed, variables_error
from cokuyo._latest import nothing_left
from cokuyo._values import (
    Batch,
    Change,
    Command,
    CommandNews,
    EveryNews,
    Gap,
    Lost,
    Reading,
    Start,
    Variable,
    read_time,
    read_value,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from cokuyo._live import Live

N = TypeVar("N")

# How many changes wait for the program at most. Then the server keeps them.
_MAX_WAITING = 50_000

_MAX_EVERY = "every change of at most {} variables can be followed at once"
_MAX_COMMANDS = "the commands of at most {} variables can be taken at once"


@dataclass(slots=True)
class _Entry:
    """One of the variables, as the program named it."""

    name: Variable
    id: int | None = None
    is_lost: bool = False


class _InOrder(Followed[N]):
    """What is given in order goes in only one subscription."""

    def __init__(self, live: Live, variables: list[Variable], limit: str) -> None:
        super().__init__(live)
        if len(variables) > MAX_ITEMS:
            raise InvalidError(limit.format(MAX_ITEMS))
        self._entries = [_Entry(name) for name in variables]
        self._names: dict[int, Variable] = {}
        self._asked: list[int] = []
        self._is_first = True

    def _ask(self) -> Names:
        names = Names()
        for position, entry in enumerate(self._entries):
            if not entry.is_lost:
                names.add(position, entry.name, entry.id)
        self._asked = names.positions()
        return names

    def answered(self, reply: wire.Reply) -> None:
        """Take what each one has now, or why it cannot be followed."""
        if reply.subscribe is None:
            raise another_answer()
        results = each(self._asked, reply.subscribe.variables)
        if self._is_first:
            refused = [
                (self._entries[position].name, result)
                for position, result in results
                if isinstance(result, ServerError)
            ]
            if refused:
                raise variables_error(refused, "followed")
        with self._news:
            readings = []
            self._began(reply.subscribe.after_seq)
            for position, result in results:
                entry = self._entries[position]
                if isinstance(result, ServerError):
                    self._lose(entry, result)
                    continue
                entry.id = result.variable
                self._names.setdefault(entry.id, entry.name)
                readings.append((position, result.value))
            if self._is_first:
                self._start(sorted(readings, key=lambda one: one[0]))
            self._is_first = False
            self._news.notify_all()

    def _began(self, after_seq: int) -> None:
        """Take from where the server goes on."""

    def _start(self, readings: list[tuple[int, wire.Value | None]]) -> None:
        """Take what each variable had at the beginning, by its position."""

    def _add_lost(self, lost: Lost) -> None:
        raise NotImplementedError

    def _lose(self, entry: _Entry, error: ServerError) -> None:
        if not entry.is_lost:
            entry.is_lost = True
            self._add_lost(Lost(entry.name, error))

    def _remove(self, ids: list[int]) -> None:
        for id_ in ids:
            for entry in self._entries:
                if entry.id == id_:
                    self._lose(entry, removed())

    def _is_over(self) -> bool:
        return all(entry.is_lost for entry in self._entries)


class Every(_InOrder[EveryNews]):
    """Every change of some variables, in order."""

    def __init__(
        self, live: Live, variables: list[Variable], after: int | None
    ) -> None:
        super().__init__(live, variables, _MAX_EVERY)
        self._after = after
        """The last batch that is complete, from which it goes on."""
        self._is_from_now = after is None
        self._batch: list[wire.Change] = []
        """The changes of a batch that is not complete."""
        self._queue: deque[tuple[EveryNews | wire.BatchInfo, list[wire.Change], int]]
        self._queue = deque()
        """Each one, with its changes and the batch that is complete after it."""
        self._waiting = 0
        """How many changes are in the queue."""
        self._is_paused = False
        self.last_seq = after or 0
        """The last batch that the program took."""

    def subscribe(self, number: int) -> wire.Request:
        """Ask for all of them, from where it was."""
        names = self._ask()
        return wire.Request(
            subscribe=wire.SubscribeRequest(
                subscription=number,
                ids=names.ids,
                paths=names.paths,
                every=wire.Every(after_seq=self._after),
            )
        )

    def _began(self, after_seq: int) -> None:
        self._go_to(after_seq)

    def _go_to(self, seq: int) -> None:
        self._after = max(self._after or 0, seq)

    def _add(
        self,
        news: EveryNews | wire.BatchInfo,
        changes: list[wire.Change] | None = None,
    ) -> None:
        self._queue.append((news, changes or [], self._after or 0))

    def _start(self, readings: list[tuple[int, wire.Value | None]]) -> None:
        if self._is_from_now:
            start = []
            for position, value in readings:
                entry = self._entries[position]
                start.append(Reading(entry.name, entry.id or 0, read_value(value)))
            self._add(Start(tuple(start)))

    def _add_lost(self, lost: Lost) -> None:
        self._add(lost)

    def receive(self, message: wire.ServerMessage) -> None:
        """Take the changes, or the news that some are missing."""
        with self._news:
            if (gap := message.gap) is not None:
                self._batch = []
                self._go_to(gap.through_seq)
                self._add(Gap(gap.through_seq))
            elif (update := message.update) is not None:
                self._batch += update.changes
                info = update.batch or wire.BatchInfo()
                if not info.more:
                    self._go_to(info.seq)
                    changes, self._batch = self._batch, []
                    if changes:
                        self._waiting += len(changes)
                        self._add(info, changes)
                self._remove(update.removed)
            self._news.notify_all()

    def is_full(self) -> bool:
        """Whether the server has to keep the next ones for a while."""
        with self._news:
            if self._waiting > _MAX_WAITING:
                self._is_paused = True
            if self._is_paused:
                self._batch = []
            return self._is_paused

    def lost(self) -> None:
        """Forget the batch that is not complete: it arrives again whole."""
        self._batch = []

    def _take(self) -> EveryNews | None:
        if not self._queue:
            if self._is_over():
                raise nothing_left()
            return None
        news, changes, seq = self._queue.popleft()
        self.last_seq = max(self.last_seq, seq)
        if not isinstance(news, wire.BatchInfo):
            return news
        self._waiting -= len(changes)
        if self._is_paused and self._waiting <= _MAX_WAITING // 2:
            self._is_paused = False
            self._live.engine.tell(self._live.resume, self)
        names = self._names
        return Batch(
            news.seq,
            read_time(news.server_time_us),
            tuple(
                Change(
                    names.get(one.variable, one.variable),
                    one.variable,
                    read_value(one.value),
                    one.write_id,
                    one.backfill,
                )
                for one in changes
            ),
        )


class Commands(_InOrder[CommandNews]):
    """What a driver has to take to its device."""

    def __init__(
        self,
        live: Live,
        variables: list[Variable],
        answer: Callable[[int, int | None, int, str | None], None],
    ) -> None:
        super().__init__(live, variables, _MAX_COMMANDS)
        self._answer = answer
        """Tells the server about a command: its variable, its write, its batch and why
        it failed."""
        self._queue: deque[CommandNews] = deque()

    def subscribe(self, number: int) -> wire.Request:
        """Ask for all of them."""
        names = self._ask()
        return wire.Request(
            subscribe=wire.SubscribeRequest(
                subscription=number,
                ids=names.ids,
                paths=names.paths,
                commands=wire.Commands(),
            )
        )

    def _add_lost(self, lost: Lost) -> None:
        self._queue.append(lost)

    def receive(self, message: wire.ServerMessage) -> None:
        """Take the commands that arrive."""
        update = message.update
        if update is None or self._end is not None:
            return
        seq = 0 if update.batch is None else update.batch.seq
        with self._news:
            for change in update.changes:
                value = read_value(change.value)
                if value is None:
                    LOG.warning(
                        "a command has a value of an unknown type, variable: %s",
                        change.variable,
                    )
                    continue
                self._queue.append(
                    Command(
                        self._names.get(change.variable, change.variable),
                        change.variable,
                        value,
                        self._answer_once(change, seq),
                    )
                )
            self._remove(update.removed)
            is_too_slow = len(self._queue) > _MAX_WAITING
            self._news.notify_all()
        if is_too_slow:
            why = "the program is too slow for the commands that arrive"
            self.end(InvalidError(why))

    def _answer_once(
        self, change: wire.Change, seq: int
    ) -> Callable[[str | None], None]:
        to_answer = [(change.variable, change.write_id, seq)]

        def answer(why: str | None) -> None:
            try:
                command = to_answer.pop()
            except IndexError:
                message = "the command is answered already"
                raise InvalidError(message) from None
            self._answer(*command, why)

        return answer

    def _take(self) -> CommandNews | None:
        if self._queue:
            return self._queue.popleft()
        if self._is_over():
            raise nothing_left()
        return None
