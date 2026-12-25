"""What can go wrong."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from cokuyo import _protocol as wire

if TYPE_CHECKING:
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


def server_error(  # noqa: PLR0913
    code: str,
    message: str,
    target: int | str | None = None,
    *,
    is_retryable: bool = False,
    retry_after: timedelta | None = None,
    items: tuple[tuple[int, ServerError], ...] = (),
) -> ServerError:
    """Make an error of the server, with its explanation."""
    text = f"{message} ({code})"
    if target is not None:
        about = f"variable {target}" if isinstance(target, int) else target
        text = f"{about}: {text}"
    if items:
        position, error = items[0]
        text = f"{text}; item {position}: {error}"
    return ServerError(text, code, message, target, is_retryable, retry_after, items)


def read_error(error: wire.Error | None) -> ServerError:
    """Read an error as the server sends it."""
    error = error or wire.Error()
    try:
        code = wire.ErrorCode(error.code or wire.ErrorCode.INTERNAL).name
    except ValueError:
        # The protocol says so of a code that is newer than the SDK.
        code = wire.ErrorCode.INTERNAL.name
    target = next(
        (one for one in (error.variable, error.path, error.field) if one is not None),
        None,
    )
    after = error.retry_after_ms
    return server_error(
        code,
        error.message,
        target,
        is_retryable=error.retryable,
        retry_after=None if after is None else timedelta(milliseconds=after),
        items=tuple((item.position, read_error(item.error)) for item in error.items),
    )


def not_connected(why: object) -> NotConnectedError:
    """Say why something could not be asked."""
    why = str(why) or type(why).__name__
    return NotConnectedError(f"there is no connection with the server: {why}")


def as_not_connected(why: Error) -> NotConnectedError:
    """Say why something that was never sent was not done."""
    is_one = isinstance(why, NotConnectedError)
    return NotConnectedError(str(why)) if is_one else not_connected(why)


def not_understood(why: object) -> NotUnderstoodError:
    """Say what is wrong in what the server answered."""
    return NotUnderstoodError(f"the answer of the server cannot be understood: {why}")


def another_answer() -> NotUnderstoodError:
    """Say that the answer is of something else."""
    return not_understood("it answers something else")


def no_answer() -> NoAnswerError:
    """Say that there was no answer."""
    return NoAnswerError("the server did not answer in time")


def write_unknown() -> WriteUnknownError:
    """Say that something that was sent may be done."""
    return WriteUnknownError(
        "nobody knows whether it was done: the connection was lost before the answer"
    )


def session_ended(error: ServerError) -> SessionEndedError:
    """Say that the session ended, and why."""
    return SessionEndedError(f"the session ended: {error}", error)


def again(error: Error) -> Error:
    """Give the same error for somebody else, since each one has its own traceback."""
    return type(error)(*error.args)


def is_of_the_token(error: Exception) -> bool:
    """Whether the server refused the token, and not something in the request."""
    return (
        isinstance(error, ServerError)
        and error.code == "UNAUTHENTICATED"
        and error.target is None
    )
