"""The last value of some variables."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cokuyo import _protocol as wire
from cokuyo._errors import (
    Error,
    NothingLeftError,
    ServerError,
    another_answer,
)
from cokuyo._feed import Followed, Names, each, removed, variables_error
from cokuyo._values import Lost, News, Update, Variable, read_value

if TYPE_CHECKING:
    from cokuyo._live import Live


@dataclass(slots=True)
class _Entry:
    """One of the variables, as the program named it."""

    name: Variable
    id: int = 0
    value: wire.Value | None = None
    is_current: bool = False
    lost: ServerError | None = None
    is_changed: bool = False
    """Whether it is in the list of those that changed."""


class Latest(Followed[News]):
    """The last value of some variables. Those that changed are given in order."""

    def __init__(
        self, live: Live, variables: list[Variable], interval_ms: int | None
    ) -> None:
        super().__init__(live)
        self._interval_ms = interval_ms
        self._entries = [_Entry(name) for name in variables]
        self._changed: deque[_Entry] = deque()
        self._left = len(variables)
        """How many are not lost."""
        self._by_id: dict[int, list[_Entry]] = {}
        """The program may name the same variable twice, by path and by id."""
        self._to_ask: deque[int] = deque()
        self._asked: list[int] = []
        self._refused: list[tuple[Variable, ServerError]] | None = []
        """Those that cannot be followed, until it opens for the first time."""

    def subscribe(self, number: int) -> wire.Request:
        """Ask for the first of them."""
        self._to_ask = deque(
            position
            for position, entry in enumerate(self._entries)
            if entry.lost is None
        )
        names = self._next_ones()
        return wire.Request(
            subscribe=wire.SubscribeRequest(
                subscription=number,
                ids=names.ids,
                paths=names.paths,
                latest=wire.Latest(interval_ms=self._interval_ms),
            )
        )

    def more(self, number: int) -> wire.Request | None:
        """Ask for the next ones, if there are any."""
        if not self._to_ask:
            return None
        names = self._next_ones()
        return wire.Request(
            add_variables=wire.AddVariablesRequest(
                subscription=number, ids=names.ids, paths=names.paths
            )
        )

    def _next_ones(self) -> Names:
        names = Names()
        while self._to_ask and not names.is_full():
            position = self._to_ask.popleft()
            entry = self._entries[position]
            names.add(position, entry.name, entry.id or None)
        self._asked = names.positions()
        return names

    def answered(self, reply: wire.Reply) -> None:
        """Take what each one has now, or why it cannot be followed."""
        answer = reply.subscribe or reply.add_variables
        if answer is None:
            raise another_answer()
        results = each(self._asked, answer.variables)
        with self._news:
            for position, result in results:
                entry = self._entries[position]
                if isinstance(result, ServerError):
                    self._lose(entry, result)
                    continue
                entry.id = result.variable
                entry.value = result.value
                entry.is_current = True
                same = self._by_id.setdefault(entry.id, [])
                if not any(one is entry for one in same):
                    same.append(entry)
                self._change(entry)
            self._news.notify_all()

    def opened(self) -> None:
        """Refuse all of them when one cannot be followed from the beginning."""
        refused, self._refused = self._refused, None
        if refused:
            raise variables_error(refused, "followed")

    def receive(self, message: wire.ServerMessage) -> None:
        """Take the new values."""
        update = message.update
        if update is None:
            return
        by_id = self._by_id
        with self._news:
            for change in update.changes:
                for entry in by_id.get(change.variable, ()):
                    entry.value = change.value
                    self._change(entry)
            for id_ in update.removed:
                for entry in by_id.pop(id_, ()):
                    self._lose(entry, removed())
            self._news.notify_all()

    def _change(self, entry: _Entry) -> None:
        if entry.lost is None and not entry.is_changed:
            entry.is_changed = True
            self._changed.append(entry)

    def _lose(self, entry: _Entry, error: ServerError) -> None:
        if self._refused is not None:
            self._refused.append((entry.name, error))
        if entry.lost is None:
            self._change(entry)
            entry.is_current = False
            entry.lost = error
            self._left -= 1

    def lost(self) -> None:
        """Give each one once more, with what was known."""
        with self._news:
            for entry in self._entries:
                if entry.is_current:
                    entry.is_current = False
                    self._change(entry)
            self._news.notify_all()

    def _take(self) -> News | None:
        if not self._changed:
            if not self._left:
                raise nothing_left()
            return None
        entry = self._changed.popleft()
        entry.is_changed = False
        if entry.lost is not None:
            return Lost(entry.name, entry.lost)
        value = read_value(entry.value)
        return Update(entry.name, entry.id, value, entry.is_current)


def nothing_left() -> Error:
    """Say that nothing is followed any more."""
    return NothingLeftError("there is nothing left to follow")
