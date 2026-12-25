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
"""

from cokuyo._client import Client, Following, FollowingEvery, connect
from cokuyo._errors import (
    ClosedError,
    Error,
    InvalidError,
    NoAnswerError,
    NotConnectedError,
    NothingLeftError,
    NotUnderstoodError,
    ServerError,
    SessionEndedError,
    UntrustedError,
    VariablesError,
    WriteUnknownError,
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
from cokuyo._native import __version__
from cokuyo._values import (
    Batch,
    Change,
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

__all__ = [
    "Batch",
    "Change",
    "Client",
    "ClosedError",
    "Connection",
    "Data",
    "Error",
    "EveryNews",
    "Following",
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
    "ServerError",
    "SessionEndedError",
    "Start",
    "Stored",
    "UntrustedError",
    "Update",
    "Value",
    "Variable",
    "VariablesError",
    "WriteUnknownError",
    "__version__",
    "connect",
]
