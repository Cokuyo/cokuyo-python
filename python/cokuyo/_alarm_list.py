"""The alarms of a folder that are not normal, as they change."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cokuyo import _protocol as wire
from cokuyo._alarms import ActiveAlarm, AlarmNews, read_alarm
from cokuyo._errors import another_answer
from cokuyo._feed import Followed
from cokuyo._latest import nothing_left

if TYPE_CHECKING:
    from cokuyo._live import Live

_PRIORITIES = {"low": 1, "medium": 2, "high": 3, "critical": 4}


class AlarmList(Followed[AlarmNews]):
    """The list of alarms. It gives how each one is at the end of several changes."""

    def __init__(
        self,
        live: Live,
        folder: wire.FolderRef,
        min_priority: int,
        *,
        with_hidden: bool,
    ) -> None:
        super().__init__(live)
        self._folder = folder
        self._min_priority = min_priority
        self._with_hidden = with_hidden
        self._known: set[int] = set()
        """The alarms that the server said."""
        self._arriving: list[wire.ActiveAlarm] = []
        """Those of a list that is not whole."""
        self._leaving: list[int] = []
        self._is_first = True
        """Whether the next list is the whole one of a new subscription."""
        self._pending: dict[int, wire.ActiveAlarm | None] = {}
        """How each alarm is that changed since the program looked."""
        self._is_current = False
        self._has_news = False
        self._alarms: dict[int, ActiveAlarm] = {}
        """The list, as the last news left it."""
        self._was_current = False

    def subscribe(self, number: int) -> wire.Request:
        """Ask for the whole list."""
        self._is_first = True
        self._arriving, self._leaving = [], []
        return wire.Request(
            subscribe_alarms=wire.SubscribeAlarmsRequest(
                subscription=number,
                folder=self._folder,
                min_priority=self._min_priority,
                include_hidden=self._with_hidden,
            )
        )

    def answered(self, reply: wire.Reply) -> None:
        """Know that the list is on its way."""
        if reply.subscribe_alarms is None:
            raise another_answer()

    def receive(self, message: wire.ServerMessage) -> None:
        """Take the alarms that changed, or the whole list."""
        update = message.alarm_update
        if update is None:
            return
        self._arriving += update.changed
        self._leaving += update.removed
        if update.more:
            return
        changed, self._arriving = self._arriving, []
        gone, self._leaving = self._leaving, []
        there = {alarm.alarm for alarm in changed}
        if update.folder_removed:
            gone = list(self._known)
        elif self._is_first:
            gone = list(self._known - there)
        self._is_first = False
        self._known = (self._known - set(gone)) | there
        with self._news:
            self._pending.update(dict.fromkeys(gone))
            self._pending.update((alarm.alarm, alarm) for alarm in changed)
            self._is_current = True
            self._has_news = True
            self._news.notify_all()
        if update.folder_removed:
            self.end(nothing_left())

    def lost(self) -> None:
        """Tell once that the list is not kept up to date."""
        with self._news:
            # Before the first list there is nothing to tell.
            self._has_news |= self._is_current
            self._is_current = False
            self._news.notify_all()

    def _take(self) -> AlarmNews | None:
        if not self._has_news:
            return None
        self._has_news = False
        pending, self._pending = self._pending, {}
        changed, gone = [], []
        for id_, sent in pending.items():
            before = self._alarms.get(id_)
            if sent is None:
                if before is not None:
                    del self._alarms[id_]
                    gone.append(before)
                continue
            alarm = read_alarm(sent)
            if alarm != before:
                self._alarms[id_] = alarm
                changed.append(alarm)
        was_current, self._was_current = self._was_current, self._is_current
        if not changed and not gone and was_current == self._is_current:
            return None
        return AlarmNews(_in_order(changed), _in_order(gone), self._is_current)

    def list(self) -> tuple[ActiveAlarm, ...]:
        """Give the whole list, as the last news left it."""
        with self._news:
            alarms = [*self._alarms.values()]
        return _in_order(alarms)


def _in_order(alarms: list[ActiveAlarm]) -> tuple[ActiveAlarm, ...]:
    """Put first those that operators need first."""
    return tuple(sorted(alarms, key=_order))


def _order(alarm: ActiveAlarm) -> tuple[bool, int, int, int]:
    activation = alarm.activation
    is_seen = activation is None or activation.acknowledged is not None
    seq = -1 if activation is None else activation.seq
    return is_seen, -_PRIORITIES.get(alarm.priority, 0), -seq, alarm.id
