"""A server that does only what a test tells it, one step at a time."""

import asyncio
import contextlib
import queue
import threading
import time
from concurrent.futures import Future

from aiohttp import WSMsgType, web
from cokuyo.v1 import (
    auth_service_pb2,
    error_pb2,
    live_pb2,
    publish_pb2,
    subscription_pb2,
    values_pb2,
)

import cokuyo
from plant import data, error

SOON = 10


def later(action, *args, **more):
    """Do something in a thread, which does not stop the tests when it never ends."""
    done = Future()

    def run():
        try:
            done.set_result(action(*args, **more))
        except BaseException as failed:  # noqa: BLE001
            done.set_exception(failed)

    threading.Thread(target=run, daemon=True).start()
    return done


class Script:
    """It lets everybody log in, and gives the test each live connection."""

    def __init__(self, tls=None):
        self.tls = tls
        self.logins = []
        """What each one logged in with."""
        self.tokens_last = 900
        self.login_takes = 0
        self.refuse = None
        """The error of the next logins."""
        self.answer = None
        """What it answers to any request, instead of a session."""
        self.lines = queue.Queue()
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        self.do(self._start())
        return self

    def __exit__(self, *_):
        self.do(self._runner.cleanup())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join()
        self.loop.close()

    def do(self, action):
        return asyncio.run_coroutine_threadsafe(action, self.loop).result(SOON)

    async def _start(self):
        app = web.Application()
        app.router.add_get("/api/v1/live", self._live)
        app.router.add_post("/api/v1/auth/{what}", self._auth)
        self._runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0, ssl_context=self.tls)
        await site.start()
        port = self._runner.addresses[0][1]
        self.address = (
            f"http://127.0.0.1:{port}" if self.tls is None else f"localhost:{port}"
        )

    async def _auth(self, request):
        body = await request.read()
        what = request.match_info["what"]
        if self.answer is not None:
            return self.answer()
        kinds = {
            "login": auth_service_pb2.LoginRequest,
            "refresh": auth_service_pb2.RefreshLoginRequest,
            "driver-login": auth_service_pb2.LoginDriverRequest,
            "service-login": auth_service_pb2.LoginServiceRequest,
        }
        self.logins.append(kinds[what].FromString(body))
        await asyncio.sleep(self.login_takes)
        if self.refuse is not None:
            return web.Response(
                status=401,
                body=self.refuse.SerializeToString(),
                content_type="application/x-protobuf",
            )
        number = len(self.logins)
        session = auth_service_pb2.Session(
            access_token=f"access-{number}",
            refresh_token=f"refresh-{number}",
            expires_us=int((time.time() + self.tokens_last) * 1e6),
        )
        # All the answers have the session in the same place.
        answer = auth_service_pb2.LoginResponse(session=session)
        return web.Response(
            body=answer.SerializeToString(), content_type="application/x-protobuf"
        )

    async def _live(self, request):
        socket = web.WebSocketResponse(max_msg_size=0)
        await socket.prepare(request)
        line = Line(self, socket, request.transport)
        self.lines.put(line)
        async for received in socket:
            if received.type == WSMsgType.BINARY:
                message = live_pb2.ClientMessage.FromString(received.data)
                line.heard.put(message)
        line.heard.put(None)
        return socket

    def connect(self, **more):
        return cokuyo.connect(self.address, token="token", **more)

    def next_line(self):
        """Wait for a connection, which has said nothing yet."""
        return self.lines.get(timeout=SOON)

    def enter(self, last_publish=None, **limits):
        """Wait for a connection, and let it in."""
        line = self.next_line()
        line.hello()
        line.welcome(last_publish, **limits)
        return line

    def is_left_alone(self, seconds):
        """Say whether nobody connects for a while."""
        try:
            self.lines.get(timeout=seconds)
        except queue.Empty:
            return True
        return False


class Line:
    """A live connection, whose messages the test reads and answers."""

    def __init__(self, script, socket, transport):
        self.script = script
        self.socket = socket
        self.transport = transport
        self.heard = queue.Queue()
        self.token = None

    def hear(self, timeout=SOON):
        """Wait for a message, or for the end, which is None."""
        return self.heard.get(timeout=timeout)

    def is_silent(self, seconds=0.2):
        try:
            self.hear(seconds)
        except queue.Empty:
            return True
        return False

    def say(self, **message):
        sent = live_pb2.ServerMessage(**message).SerializeToString()
        self.script.do(self.socket.send_bytes(sent))

    def drop(self):
        """Cut it, without a word."""
        self.script.loop.call_soon_threadsafe(self.transport.abort)
        with contextlib.suppress(queue.Empty):
            while self.hear() is not None:
                pass

    def hello(self):
        self.token = self.hear().hello.access_token
        return self.token

    def welcome(self, last_publish=None, max_message_bytes=4 << 20, ping=10_000):
        limits = live_pb2.ConnectionLimits(
            max_message_bytes=max_message_bytes, ping_interval_ms=ping
        )
        self.say(welcome=live_pb2.Welcome(limits=limits, last_publish=last_publish))

    def goodbye(self, reason, why=None):
        self.say(goodbye=live_pb2.Goodbye(reason=f"GOODBYE_REASON_{reason}", error=why))

    # Requests.

    def asked(self, what):
        """Wait for a request of a kind, and give its number too."""
        request = self.hear().request
        assert request.WhichOneof("body") == what
        return request.request_id, getattr(request, what)

    def reply(self, number, **result):
        self.say(reply=live_pb2.Reply(request_id=number, **result))

    def stored_write(self, number, seq):
        self.reply(number, write_values=values_pb2.WriteValuesResponse(seq=seq))

    def open(self, number, values, after=0, what="subscribe"):
        """Say what the variables of a subscription have."""
        kinds = {
            "subscribe": subscription_pb2.SubscribeResponse,
            "add_variables": subscription_pb2.AddVariablesResponse,
            "read_values": values_pb2.ReadValuesResponse,
        }
        reply = kinds[what](variables=[current(*one) for one in values])
        if after:
            reply.after_seq = after
        self.reply(number, **{what: reply})

    def update(self, number, seq, values, *, more=False, removed=()):
        changes = [
            subscription_pb2.Change(variable=id_, value=data(value))
            for id_, value in values
        ]
        self.say(
            update=subscription_pb2.Update(
                subscription=number,
                batch=subscription_pb2.BatchInfo(seq=seq, more=more),
                changes=changes,
                removed=removed,
            )
        )

    # What a driver publishes.

    def published(self):
        """Give the number of what is published, and its first value or quality."""
        message = self.hear()
        assert message.WhichOneof("message") == "publish"
        reading = message.publish.integrations[0].readings[0]
        kind = reading.WhichOneof("reading")
        if kind == "value":
            return message.publish.number, reading.value.data.int_value
        if kind == "write_result":
            return message.publish.number, reading.write_result
        return message.publish.number, "quality"

    def stored(self, number, **more):
        self.say(stored=publish_pb2.Stored(number=number, seq=1, **more))

    def not_stored(self, number, why):
        self.say(not_stored=publish_pb2.NotStored(number=number, error=why))


def current(id_, value):
    if value is None:
        return values_pb2.VariableResult(error=error("NOT_FOUND", "there is none"))
    return values_pb2.VariableResult(
        current=values_pb2.CurrentValue(variable=id_, value=data(value))
    )


def unavailable(**more):
    return error_pb2.Error(
        code="UNAVAILABLE", message="the disk fails", retryable=True, **more
    )
