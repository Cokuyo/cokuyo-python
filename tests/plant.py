"""A simulated server, which a test can cut or leave without words."""

import asyncio
import contextlib
import threading
import time

from aiohttp import WSMsgType, web
from cokuyo.v1 import (
    active_alarms_pb2,
    auth_service_pb2,
    error_pb2,
    live_pb2,
    publish_pb2,
    subscription_pb2,
    values_pb2,
)

import cokuyo

SOURCE_TIME = 1_700_000_000_123_456


class Plant:
    """It has variables and a log of batches, as the real one."""

    def __init__(self):
        self.address = ""
        self.paths = {}
        self.values = {}
        self.log = []
        self.first_kept = 0
        """The changes before this batch are forgotten."""
        self.is_silent = False
        """It takes the writes, and says nothing of them."""
        self.is_down = False
        """It refuses the live connections."""
        self.refuse = None
        """The error of the next writes."""
        self.write_ids = {}
        self.published = []
        self.asked = []
        self.pages = []
        """What it answers to who asks for the history or the events: the cursors are
        positions."""
        self.file = []
        """The parts of what it lets download. With ``None``, it is cut there."""
        self.alarms = {}
        """Those that are not normal, by id."""
        self.alarm_results = []
        """What it answers to what is asked of them."""
        self.lines = set()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        self._do(self._start())
        return self

    def __exit__(self, *_):
        self._do(self._stop())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join()
        self._loop.close()

    def connect(self, token="token of the line", **more):
        return cokuyo.connect(self.address, token=token, **more)

    def connect_driver(self, token="token of the oven", **more):
        return cokuyo.connect_driver(self.address, token=token, **more)

    def _do(self, action):
        done = asyncio.run_coroutine_threadsafe(action, self._loop)
        return done.result(10)

    async def _start(self):
        app = web.Application()
        app.router.add_get("/api/v1/live", self._live)
        app.router.add_post("/api/v1/auth/{what}", self._auth)
        app.router.add_get("/api/v1/history", self._history)
        app.router.add_get("/api/v1/history/export", self._export)
        app.router.add_get("/api/v1/events", self._history)
        app.router.add_get("/api/v1/events/verification", self._history)
        app.router.add_get("/api/v1/events/export", self._export)
        self._runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.address = f"http://127.0.0.1:{self._runner.addresses[0][1]}"

    async def _stop(self):
        await self._cut()
        await self._runner.cleanup()

    # What a test does.

    def add(self, number, path, value):
        self.paths[number] = path
        self.values[number] = None if value is None else data(value)

    def set(self, number, value, **more):
        """Change a value, in a batch of its own."""
        self._do(self._change([(number, data(value))], **more))

    def remove(self, number):
        async def remove():
            del self.paths[number]
            for line in self.lines:
                await line.remove(number)

        self._do(remove())

    def set_alarm(self, number, alarm):
        """Change an alarm, or take it off the list."""

        async def change():
            if alarm is None:
                del self.alarms[number]
                more = {"removed": [number]}
            else:
                self.alarms[number] = alarm
                more = {"changed": [alarm]}
            for line in self.lines:
                for subscription in line.alarm_subscriptions:
                    update = active_alarms_pb2.AlarmUpdate(
                        subscription=subscription, **more
                    )
                    await line.say(alarm_update=update)

        self._do(change())

    def cut(self):
        self._do(self._cut())

    async def _cut(self):
        for line in list(self.lines):
            with contextlib.suppress(OSError):
                line.socket.get_extra_info("socket").shutdown(2)
        while self.lines:  # noqa: ASYNC110
            await asyncio.sleep(0.01)

    async def _change(self, changes, write_id=None, *, late=False):
        batch = []
        for number, value in changes:
            if not late:
                self.values[number] = value
            batch.append(
                subscription_pb2.Change(
                    variable=number, value=value, write_id=write_id, backfill=late
                )
            )
        self.log.append(batch)
        for line in list(self.lines):
            # It may have just left.
            with contextlib.suppress(ConnectionResetError):
                await line.tell(len(self.log), batch)
        return len(self.log)

    # What it answers.

    async def _auth(self, request):
        what = request.match_info["what"]
        body = await request.read()
        session = auth_service_pb2.Session(
            access_token="access", expires_us=int((time.time() + 900) * 1e6)
        )
        if what == "service-login":
            asked = auth_service_pb2.LoginServiceRequest.FromString(body)
            answer = auth_service_pb2.LoginServiceResponse(session=session)
            if asked.token == "revoked":
                answer = error("UNAUTHENTICATED", "the token does not work")
        elif what == "login":
            asked = auth_service_pb2.LoginRequest.FromString(body)
            session.refresh_token = "refresh"
            answer = auth_service_pb2.LoginResponse(session=session)
        elif what == "driver-login":
            asked = auth_service_pb2.LoginDriverRequest.FromString(body)
            answer = auth_service_pb2.LoginDriverResponse(session=session)
        else:
            asked = what
            answer = auth_service_pb2.LogoutResponse()
        self.asked.append(asked)
        return web.Response(
            status=401 if isinstance(answer, error_pb2.Error) else 200,
            body=answer.SerializeToString(),
            content_type="application/x-protobuf",
        )

    async def _history(self, request):
        self.asked.append(list(request.query.items()))
        page = self.pages[int(request.query.get("cursor", 0))]
        return web.Response(
            status=403 if isinstance(page, error_pb2.Error) else 200,
            body=page.SerializeToString(),
            content_type="application/x-protobuf",
        )

    async def _export(self, request):
        self.asked.append(list(request.query.items()))
        response = web.StreamResponse(headers={"Content-Type": "text/csv"})
        await response.prepare(request)
        for part in self.file:
            if part is None:
                await asyncio.sleep(0.1)
                request.transport.abort()
                break
            await response.write(part)
        return response

    async def _live(self, request):
        if self.is_down:
            return web.Response(status=503)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        line = Line(self, socket)
        try:
            await line.run()
        finally:
            self.lines.discard(line)
        return socket

    def find(self, request):
        """Give the variables of a request, or why there are none."""
        for number in request.ids:
            yield number if number in self.paths else None
        numbers = {path: number for number, path in self.paths.items()}
        for path in request.paths:
            yield numbers.get(path)

    def results(self, request):
        for number in self.find(request):
            result = values_pb2.VariableResult()
            if number is None:
                result.error.CopyFrom(error("NOT_FOUND", "there is none"))
            else:
                result.current.variable = number
                if self.values[number] is not None:
                    result.current.value.CopyFrom(self.values[number])
            yield result


class Line:
    """A live connection."""

    def __init__(self, plant, socket):
        self.plant = plant
        self.socket = socket
        self.subscriptions = {}
        self.alarm_subscriptions = set()

    async def say(self, **message):
        message = live_pb2.ServerMessage(**message)
        await self.socket.send_bytes(message.SerializeToString())

    async def run(self):
        async for received in self.socket:
            if received.type != WSMsgType.BINARY:
                continue
            message = live_pb2.ClientMessage.FromString(received.data)
            match message.WhichOneof("message"):
                case "hello":
                    limits = live_pb2.ConnectionLimits(
                        max_message_bytes=4 * 1024 * 1024, ping_interval_ms=10_000
                    )
                    last = len(self.plant.published)
                    welcome = live_pb2.Welcome(limits=limits, last_publish=last)
                    await self.say(welcome=welcome)
                    self.plant.lines.add(self)
                case "publish":
                    await self.publish(message.publish)
                case "request":
                    await self.answer(message.request)

    async def answer(self, request):
        what = request.WhichOneof("body")
        body = getattr(request, what)
        reply = live_pb2.Reply(request_id=request.request_id)
        then = []
        match what:
            case "read_values":
                reply.read_values.variables.extend(self.plant.results(body))
            case "write_values" | "act_on_alarms":
                do = self.write if what == "write_values" else self.act
                if not await do(body, reply):
                    return
            case "subscribe":
                then = self.subscribe(body, reply)
            case "subscribe_alarms":
                then = self.subscribe_alarms(body, reply)
            case "unsubscribe":
                self.alarm_subscriptions.discard(body.subscription)
                if not body.ids:
                    self.subscriptions.pop(body.subscription, None)
                reply.unsubscribe.SetInParent()
        await self.say(reply=reply)
        for message in then:
            await self.say(**message)

    async def publish(self, publish):
        plant = self.plant
        number = publish.number
        if plant.refuse is not None:
            refused = publish_pb2.NotStored(number=number, error=plant.refuse)
            await self.say(not_stored=refused)
            return
        assert number == len(plant.published) + 1
        plant.published.append(publish)
        if not plant.is_silent:
            await self.say(stored=publish_pb2.Stored(number=number, seq=1))

    async def write(self, body, reply):
        self.plant.asked.append(body)
        if self.plant.refuse is not None:
            reply.error.CopyFrom(self.plant.refuse)
            return True
        again = body.write_id in self.plant.write_ids
        if not again:
            changes = []
            for new in body.values:
                asked = values_pb2.ReadValuesRequest()
                if new.variable.HasField("id"):
                    asked.ids.append(new.variable.id)
                else:
                    asked.paths.append(new.variable.path)
                time_us = new.source_time_us or SOURCE_TIME
                value = values_pb2.Value(
                    data=new.data, source_time_us=time_us, quality="QUALITY_GOOD"
                )
                changes.append((next(self.plant.find(asked)), value))
            seq = await self.plant._change(changes, body.write_id)
            self.plant.write_ids[body.write_id] = seq
        reply.write_values.seq = self.plant.write_ids[body.write_id]
        reply.write_values.already_stored = again
        return not self.plant.is_silent

    async def act(self, body, reply):
        self.plant.asked.append(body)
        for result in self.plant.alarm_results:
            reply.act_on_alarms.results.add(**result)
        return not self.plant.is_silent

    def subscribe_alarms(self, body, reply):
        self.plant.asked.append(body)
        self.alarm_subscriptions.add(body.subscription)
        reply.subscribe_alarms.SetInParent()
        update = active_alarms_pb2.AlarmUpdate(
            subscription=body.subscription, changed=self.plant.alarms.values()
        )
        return [{"alarm_update": update}]

    def subscribe(self, body, reply):
        results = list(self.plant.results(body))
        reply.subscribe.variables.extend(results)
        reply.subscribe.after_seq = len(self.plant.log)
        if any(result.HasField("error") for result in results):
            return []
        numbers = {result.current.variable for result in results}
        self.subscriptions[body.subscription] = numbers
        if body.WhichOneof("mode") != "every" or not body.every.HasField("after_seq"):
            return []
        after = body.every.after_seq
        reply.subscribe.after_seq = after
        then = []
        if after < self.plant.first_kept:
            after = self.plant.first_kept
            gap = subscription_pb2.Gap(
                subscription=body.subscription, through_seq=after
            )
            then.append({"gap": gap})
        for seq, batch in enumerate(self.plant.log[after:], after + 1):
            then += self.update(body.subscription, seq, batch)
        return then

    def update(self, subscription, seq, batch):
        numbers = self.subscriptions[subscription]
        changes = [change for change in batch if change.variable in numbers]
        if changes:
            info = subscription_pb2.BatchInfo(seq=seq, server_time_us=SOURCE_TIME)
            update = subscription_pb2.Update(
                subscription=subscription, batch=info, changes=changes
            )
            yield {"update": update}

    async def tell(self, seq, batch):
        for subscription in list(self.subscriptions):
            for message in self.update(subscription, seq, batch):
                await self.say(**message)

    async def remove(self, number):
        for subscription, numbers in self.subscriptions.items():
            if number in numbers:
                info = subscription_pb2.BatchInfo(seq=len(self.plant.log))
                update = subscription_pb2.Update(
                    subscription=subscription, batch=info, removed=[number]
                )
                await self.say(update=update)


def data(value, quality="QUALITY_GOOD", reason="REASON_UNSPECIFIED"):
    kind = {bool: "bool", int: "int", float: "float", str: "text"}[type(value)]
    return values_pb2.Value(
        data=values_pb2.Data(**{f"{kind}_value": value}),
        source_time_us=SOURCE_TIME,
        quality=quality,
        reason=reason,
    )


def error(code, message, **more):
    return error_pb2.Error(code=code, message=message, **more)
