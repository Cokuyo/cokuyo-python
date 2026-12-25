"""Client of the Cokuyo SCADA platform.

A program connects once, and the SDK takes care of the cuts of the network: it
connects again, follows the same variables and catches up.

    import cokuyo

    with cokuyo.connect("https://planta-norte", token=token) as plant:
        plant.write("/north/pump1/start", True)
        for news in plant.follow("/north/line1/temperature"):
            print(news)

- `Client.follow` gives the last value of each variable, as screens need.
- `Client.follow_every` gives every change, in order, as programs that count or
  copy need.
- `Client.read` and `Client.write` do it once.
- `Client.history` gives what they had in the past, for a chart or a report.
- `Client.events` searches what happened: alarms, what the server did, and who changed
  what.
- `Client.follow_alarms` gives the alarms that need attention, and `Client.acknowledge`
  says that somebody takes care of them.

A program that reads a machine or a system by itself and gives its values to Cokuyo is a
`Driver` instead, which comes from `connect_driver`.
"""

from cokuyo._alarms import (
    ActiveAlarm,
    Alarm,
    AlarmAcknowledgement,
    AlarmActivation,
    AlarmNews,
    AlarmOutOfService,
    AlarmShelving,
    SeenAlarm,
)
from cokuyo._client import (
    Client,
    Commands,
    Driver,
    Following,
    FollowingAlarms,
    FollowingEvery,
    connect,
    connect_driver,
)
from cokuyo._errors import (
    AlarmsError,
    ClosedError,
    Error,
    InvalidError,
    NoAnswerError,
    NotConnectedError,
    NothingLeftError,
    NotUnderstoodError,
    ReplacedError,
    ServerError,
    SessionEndedError,
    UntrustedError,
    VariablesError,
    WriteUnknownError,
)
from cokuyo._events import (
    AlarmPriority,
    ChainProblem,
    Event,
    EventAuthor,
    EventCategory,
    EventFilter,
    EventJournal,
    EventObject,
    EventPages,
    Verified,
)
from cokuyo._history import (
    HistoryFile,
    HistoryGap,
    HistoryInterval,
    HistorySeries,
    HistoryValues,
    Moment,
    Past,
)
from cokuyo._values import (
    Batch,
    Change,
    Command,
    CommandNews,
    Connection,
    Data,
    EveryNews,
    Gap,
    Lost,
    News,
    Quality,
    Reading,
    Start,
    Stored,
    Update,
    Value,
    Variable,
)
from cokuyo._version import __version__

__all__ = [
    "ActiveAlarm",
    "Alarm",
    "AlarmAcknowledgement",
    "AlarmActivation",
    "AlarmNews",
    "AlarmOutOfService",
    "AlarmPriority",
    "AlarmShelving",
    "AlarmsError",
    "Batch",
    "ChainProblem",
    "Change",
    "Client",
    "ClosedError",
    "Command",
    "CommandNews",
    "Commands",
    "Connection",
    "Data",
    "Driver",
    "Error",
    "Event",
    "EventAuthor",
    "EventCategory",
    "EventFilter",
    "EventJournal",
    "EventObject",
    "EventPages",
    "EveryNews",
    "Following",
    "FollowingAlarms",
    "FollowingEvery",
    "Gap",
    "HistoryFile",
    "HistoryGap",
    "HistoryInterval",
    "HistorySeries",
    "HistoryValues",
    "InvalidError",
    "Lost",
    "Moment",
    "News",
    "NoAnswerError",
    "NotConnectedError",
    "NotUnderstoodError",
    "NothingLeftError",
    "Past",
    "Quality",
    "Reading",
    "ReplacedError",
    "SeenAlarm",
    "ServerError",
    "SessionEndedError",
    "Start",
    "Stored",
    "UntrustedError",
    "Update",
    "Value",
    "Variable",
    "VariablesError",
    "Verified",
    "WriteUnknownError",
    "__version__",
    "connect",
    "connect_driver",
]
