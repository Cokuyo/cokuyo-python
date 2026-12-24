"""Reading and writing."""

import pickle
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

import cokuyo
from cokuyo import Quality, Reading, Value

TIME = datetime(2023, 11, 14, 22, 13, 20, 123456, tzinfo=timezone.utc)


def test_reads_one_or_several(client):
    speed = Reading("/north/speed", 1, Value(10, TIME, Quality.GOOD, None))
    assert client.read("/north/speed") == speed
    assert client.read(["/north/speed"]) == [speed]
    readings = client.read(["/north/name", 2, "/north/speed"])
    assert [reading.name for reading in readings] == ["/north/name", 2, "/north/speed"]
    assert readings[0].value is None
    assert readings[1].value.data is True
    assert readings[2] == speed
    assert client.read([]) == []


def test_quality(plant, client):
    from plant import data  # noqa: PLC0415

    plant.values[1] = data(1, "QUALITY_BAD", "REASON_COMMUNICATION_FAILURE")
    plant.values[2] = data(False, "QUALITY_UNCERTAIN")  # noqa: FBT003
    bad, uncertain = client.read([1, 2])
    assert not bad.value.is_good
    assert (bad.value.quality, bad.value.reason) == (
        Quality.BAD,
        "COMMUNICATION_FAILURE",
    )
    assert (uncertain.value.quality, uncertain.value.reason) == (
        Quality.UNCERTAIN,
        None,
    )


def test_times_that_python_does_not_have(plant, client):
    ten_thousand_years = 10_000 * 366 * 24 * 60 * 60 * 1_000_000
    plant.values[1].source_time_us = ten_thousand_years
    assert client.read(1).value.time.year == 9999
    # Windows has no times before 1601, and the Rust SDK gives 1970 instead.
    plant.values[1].source_time_us = -ten_thousand_years
    assert client.read(1).value.time.year == (1970 if sys.platform == "win32" else 1)


def test_says_which_cannot_be_read(client):
    with pytest.raises(cokuyo.VariablesError, match="/north/none") as caught:
        client.read(["/north/speed", "/north/none", 77])
    refused = dict(caught.value.refused)
    assert list(refused) == ["/north/none", 77]
    assert refused[77].code == "NOT_FOUND"


@pytest.mark.parametrize("value", [True, 7, -(2**63), 1.5, "on", ""])
def test_writes_each_type(client, value):
    client.write("/north/name", value)
    data = client.read("/north/name").value.data
    assert (type(data), data) == (type(value), value)


def test_writes_numbers_of_other_libraries(client):
    client.write(1, Fraction(1, 2))
    assert client.read(1).value.data == 0.5
    with pytest.raises(TypeError, match="not list"):
        client.write(1, [1])
    with pytest.raises(OverflowError):
        client.write(1, 2**63)
    with pytest.raises(TypeError, match="not by a bool"):
        client.write(True, 1)  # noqa: FBT003


def test_writes_several_with_their_time(plant, client):
    time = datetime(2026, 1, 2, tzinfo=timezone(timedelta(hours=-5)))
    stored = client.write_all({"/north/speed": 20, 2: False}, time=time)
    assert stored.seq == 1
    assert plant.write_ids == {stored.write_id: 1}
    speed, running = client.read([1, 2])
    assert (speed.value.data, running.value.data) == (20, False)
    assert speed.value.time == time
    old = datetime(1969, 7, 20, 20, 17, 40, 1, tzinfo=timezone.utc)
    client.write(1, 1, time=old)
    assert client.read(1).value.time == old
    with pytest.raises(cokuyo.InvalidError, match="time zone"):
        client.write(1, 1, time=datetime(2026, 1, 2))  # noqa: DTZ001


def test_a_refused_write_is_sent_once(plant, client):
    from plant import error  # noqa: PLC0415

    item = {"position": 0, "error": error("TYPE_MISMATCH", "it is an int")}
    plant.refuse = error(
        "RATE_LIMITED",
        "slower",
        path="/north/speed",
        retryable=True,
        retry_after_ms=1500,
        items=[item],
    )
    with pytest.raises(cokuyo.ServerError) as caught:
        client.write("/north/speed", 1)
    refused = pickle.loads(pickle.dumps(caught.value))  # noqa: S301
    assert (refused.code, refused.message) == ("RATE_LIMITED", "slower")
    assert refused.target == "/north/speed"
    assert refused.is_retryable
    assert refused.retry_after == timedelta(seconds=1.5)
    assert [(at, why.code) for at, why in refused.items] == [(0, "TYPE_MISMATCH")]
    assert str(refused).startswith("/north/speed: slower (RATE_LIMITED)")
    assert len([asked for asked in plant.asked if hasattr(asked, "write_id")]) == 1


def test_a_write_without_an_answer(plant, client):
    plant.is_silent = True
    with pytest.raises(cokuyo.WriteUnknownError):
        client.write(1, 5, give_up_after=0.3)
    # Once it answers again, the same write is not done twice.
    wrote = threading.Thread(target=client.write, args=(1, 6))
    wrote.start()
    while client.read(1).value.data != 6:
        time.sleep(0.01)
    plant.is_silent = False
    plant.cut()
    wrote.join(10)
    assert not wrote.is_alive()
    assert len(plant.log) == 2


def test_times_to_wait(plant, client):
    for wait in (-1, float("nan"), float("inf")):
        with pytest.raises(cokuyo.InvalidError):
            client.read(1, give_up_after=wait)
    with pytest.raises(cokuyo.InvalidError, match="10 minutes"):
        client.write(1, 1, give_up_after=601)
    plant.is_down = True
    with pytest.raises(cokuyo.NotConnectedError):
        client.read(1, give_up_after=0.2)
    assert client.connection.state == "lost"
    assert isinstance(client.connection.error, cokuyo.Error)


def test_python_goes_on_while_it_waits(plant, client):
    def write():
        with pytest.raises(cokuyo.WriteUnknownError):
            client.write(1, 5, give_up_after=0.5)

    plant.is_silent = True
    count = 0
    wrote = threading.Thread(target=write)
    wrote.start()
    while wrote.is_alive():
        count += 1
        time.sleep(0.001)
    assert count > 50


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="only in Unix")
def test_ctrl_c_ends_the_wait(client):
    before = signal.signal(signal.SIGALRM, signal.default_int_handler)
    try:
        with client.follow(1) as line:
            line.next()
            signal.setitimer(signal.ITIMER_REAL, 0.2)
            since = time.monotonic()
            with pytest.raises(KeyboardInterrupt):
                line.next()
            assert time.monotonic() - since < 2
            # It goes on working after it.
            client.write(1, 11)
            assert line.next(5).value.data == 11
    finally:
        signal.signal(signal.SIGALRM, before)
