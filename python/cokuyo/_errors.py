"""What can go wrong."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import timedelta

    from cokuyo._values import Variable


class Error(Exception):
    """Why something was not done. Every other error of the SDK is one of these."""

    def __str__(self) -> str:
        """Give the explanation, without the rest of what the error has."""
        return str(self.args[0]) if self.args else ""


class ServerError(Error):
    """The server refused it."""

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        text: str,
        code: str,
        message: str,
        target: int | str | None,
        is_retryable: bool,  # noqa: FBT001
        retry_after: timedelta | None,
        items: tuple[tuple[int, ServerError], ...],
    ) -> None:
        super().__init__(text, code, message, target, is_retryable, retry_after, items)
        self.code = code
        """What programs look at, such as ``"PERMISSION_DENIED"``."""
        self.message = message
        """An explanation in English, for people."""
        self.target = target
        """What it is about, when it is about one thing: the id of a variable, a
        path, which begins with ``/``, or a field of the request."""
        self.is_retryable = is_retryable
        """Whether the same may simply be asked again. The SDK never does it by
        itself with a write: another one may have followed it, and the old value
        would win."""
        self.retry_after = retry_after
        """How long to wait before that, when the server knows."""
        self.items = items
        """What is wrong with each item, by its position from 0, when several were
        asked at once."""


class VariablesError(Error):
    """Some variables cannot be read or followed, so none is."""

    def __init__(
        self, text: str, refused: tuple[tuple[Variable, ServerError], ...]
    ) -> None:
        super().__init__(text, refused)
        self.refused = refused
        """Each of those variables, as the program named it, and why."""


class AlarmsError(Error):
    """The server refused what was asked of some alarms. That of the others is done."""

    def __init__(self, text: str, refused: tuple[tuple[int, ServerError], ...]) -> None:
        super().__init__(text, refused)
        self.refused = refused
        """The id of each of those alarms, and why."""


class WriteUnknownError(Error):
    """What was asked had no answer in time: it may be done or not.

    It is something that was written, published or asked of some alarms.

    Look at the variable, or at the machine, before writing again.
    """


class NotConnectedError(Error):
    """It could not be asked, so it was not done, as when the network is down."""


class NoAnswerError(Error):
    """The server did not answer in time something that changes nothing."""


class UntrustedError(Error):
    """The certificate of the server is not trusted.

    Whoever knows the server can compare the fingerprint of its key with the one
    that ``cokuyo-server init`` showed, and trust it with the ``key`` of `connect`.
    """

    def __init__(self, text: str, fingerprint: str) -> None:
        super().__init__(text, fingerprint)
        self.fingerprint = fingerprint
        """The fingerprint of the key of the server."""


class SessionEndedError(Error):
    """The session ended, and the program has to connect again."""

    def __init__(self, text: str, error: ServerError) -> None:
        super().__init__(text, error)
        self.error = error
        """The answer of the server."""


class InvalidError(Error, ValueError):
    """The program asked for something that cannot be."""


class NotUnderstoodError(Error):
    """What answers is not a Cokuyo server, or is one that is too new."""


class ReplacedError(Error):
    """Another program connected with the token of the same External driver.

    It takes one at a time. This one does not try again, or both would do it for
    ever.
    """


class NothingLeftError(Error):
    """None of the variables is followed any more.

    They were removed, or the account may no longer view them.
    """


class ClosedError(Error):
    """The program closed it, or it belongs to the process that this one forked."""
