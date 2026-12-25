"""Who is logged in at a server."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeVar

from cokuyo import _protocol as wire
from cokuyo._engine import now
from cokuyo._errors import (
    Error,
    ServerError,
    SessionEndedError,
    again,
    is_of_the_token,
    not_understood,
    server_error,
    session_ended,
)
from cokuyo._wire import Message

if TYPE_CHECKING:
    from cokuyo._engine import Engine
    from cokuyo._rest import File, Http

A = TypeVar("A", bound=Message)

CLIENT = wire.ClientKind.CLIENT_KIND_SDK

# How long before its end a token is changed for another, in seconds. It is a third of
# what it lasts when that is less.
_MARGIN = 60.0


@dataclass(frozen=True, slots=True)
class Login:
    """What a program logs in with: a token, or an email and its password."""

    token: str | None = field(default=None, repr=False)
    is_driver: bool = False
    email: str = ""
    password: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class Token:
    """An access token."""

    secret: str = field(repr=False)
    renew_at: float
    """When to change it for another, before it ends."""

    def is_good(self, refused: Token | None) -> bool:
        """Whether it can be used, unless it is the one that the server refused."""
        is_refused = refused is not None and refused.secret == self.secret
        return not is_refused and now() < self.renew_at


class Auth:
    """A login, and the token that it has now."""

    def __init__(self, engine: Engine, http: Http, login: Login) -> None:
        self.http = http
        self._engine = engine
        self._login = login
        self._token: Token | None = None
        self._refresh_token = ""
        """What a person has to ask for the next token, which works only once."""
        self._renewing: asyncio.Task[Token] | None = None

    async def log_in(self) -> None:
        """Log in for the first time."""
        if self._login.token is not None:
            await self.token()
            return
        request = wire.LoginRequest(
            email=self._login.email, password=self._login.password, client=CLIENT
        )
        self._login = Login()
        self._use(*await self.http.send(request, wire.LoginResponse, None))

    async def token(self, refused: Token | None = None) -> Token:
        """Give a token that is good, and another one when the server refused it."""
        if self._token is not None and self._token.is_good(refused):
            return self._token
        if self._renewing is None:
            self._renewing = self._engine.start(self._renew())
            self._renewing.add_done_callback(self._renewed)
        try:
            # The server gives each session only once, so nothing stops it halfway.
            return await asyncio.shield(self._renewing)
        except Error as error:
            raise again(error) from error

    def _renewed(self, done: asyncio.Task[Token]) -> None:
        self._renewing = None
        if not done.cancelled():
            # Whoever asked for it may be gone.
            done.exception()

    async def _renew(self) -> Token:
        # If no other is given, this one is not tried again.
        self._token = None
        token = self._login.token
        if token is not None and self._login.is_driver:
            driver = wire.LoginDriverRequest(token=token, client=CLIENT)
            return self._use(
                *await self.http.send(driver, wire.LoginDriverResponse, None)
            )
        if token is not None:
            service = wire.LoginServiceRequest(token=token, client=CLIENT)
            return self._use(
                *await self.http.send(service, wire.LoginServiceResponse, None)
            )
        if not self._refresh_token:
            why = "there is no session: nobody logged in, or they logged out"
            raise session_ended(server_error("UNAUTHENTICATED", why))
        request = wire.RefreshLoginRequest(refresh_token=self._refresh_token)
        try:
            answer = await self.http.send(request, wire.RefreshLoginResponse, None)
        except ServerError as error:
            if error.code == "UNAUTHENTICATED":
                raise session_ended(error) from error
            raise
        return self._use(*answer)

    def _use(
        self,
        answer: wire.LoginResponse
        | wire.LoginServiceResponse
        | wire.LoginDriverResponse
        | wire.RefreshLoginResponse,
        server_time: float | None,
    ) -> Token:
        session = answer.session
        if session is None or not session.access_token:
            why = "it has no session"
            raise not_understood(why)
        clock = time.time() if server_time is None else server_time
        left = max(0.0, session.expires_us / 1e6 - clock)
        token = Token(session.access_token, now() + left - min(_MARGIN, left / 3))
        self._refresh_token = session.refresh_token
        self._token = token
        return token

    async def call(self, request: Message, answer: type[A]) -> A:
        """Ask something as whoever is logged in."""
        token = await self.token()
        try:
            return (await self.http.send(request, answer, token.secret))[0]
        except ServerError as error:
            if not is_of_the_token(error):
                raise
        # It was not done, so it may be asked again.
        token = await self.token(token)
        return (await self.http.send(request, answer, token.secret))[0]

    async def download(self, request: Message) -> File:
        """Ask for a file as whoever is logged in."""
        token = await self.token()
        try:
            return await self.http.download(request, token.secret)
        except ServerError as error:
            if not is_of_the_token(error):
                raise
        token = await self.token(token)
        return await self.http.download(request, token.secret)

    async def log_out(self) -> None:
        """Log out, and forget the session also when it had already ended."""
        try:
            await self.call(wire.LogoutRequest(), wire.LogoutResponse)
        except SessionEndedError:
            pass
        except ServerError as error:
            if error.code != "UNAUTHENTICATED":
                raise
        self._token = None
        self._refresh_token = ""
