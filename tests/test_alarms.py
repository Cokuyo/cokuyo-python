"""The alarms that need attention."""

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

import cokuyo

ANA = {"name": "Ana", "kind": "EVENT_AUTHOR_KIND_USER"}
DONE = {}
BEFORE = {"already_done": True}


@pytest.fixture
def alarm(client):  # noqa: ARG001
    """Give the message of an alarm, once it is made."""
    from cokuyo.v1.active_alarms_pb2 import ActiveAlarm  # noqa: PLC0415

    return ActiveAlarm


@pytest.fixture
def active(alarm):
    """Make alarms that are active since a batch."""

    def active(number, seq, priority="HIGH", **more):
        value = {"data": {"int_value": 90}, "quality": "QUALITY_GOOD"}
        return alarm(
            alarm=number,
            variable=1,
            path="/north/speed",
            priority=f"ALARM_PRIORITY_{priority}",
            message=f"alarm {number}",
            activation={"seq": seq, "value": value, **more},
        )

    return active


def ids(alarms):
    return [alarm.id for alarm in alarms]


def test_the_list_is_kept_also_after_a_cut(plant, client, active):
    plant.alarms = {
        1: active(1, 5, acknowledged={"by": ANA, "comment": "on my way"}),
        2: active(2, 6),
        3: active(3, 4, "CRITICAL"),
    }
    with client.follow_alarms("/north", min_priority="medium") as alarms:
        assert alarms.list == ()
        news = alarms.next(5)
        assert ids(news.changed) == ids(alarms.list) == [3, 2, 1]
        assert (news.gone, news.is_current) == ((), True)
        [request] = [one for one in plant.asked if hasattr(one, "folder")]
        assert (request.folder.path, request.min_priority) == ("/north", 2)
        last = alarms.list[2].activation
        assert (last.seq, last.value.data, last.is_over) == (5, 90, False)
        assert (last.acknowledged.by.name, last.acknowledged.by.kind) == ("Ana", "user")
        assert last.acknowledged.comment == "on my way"

        plant.set_alarm(3, None)
        assert [alarm.priority for alarm in alarms.next(5).gone] == ["critical"]
        plant.is_down = True
        plant.cut()
        assert alarms.next(5) == cokuyo.AlarmNews((), (), is_current=False)
        assert ids(alarms.list) == [2, 1]
        plant.alarms = {1: plant.alarms[1], 4: active(4, 8)}
        plant.is_down = False
        news = alarms.next(20)
        assert (ids(news.changed), ids(news.gone)) == ([4], [2])
        assert news.is_current


def test_those_that_are_hidden_say_why(plant, client, alarm):
    until = datetime(2026, 12, 25, 8, tzinfo=timezone.utc)
    until_us = int(until.timestamp() * 1e6)
    plant.alarms[7] = alarm(
        alarm=7,
        shelved={"by": ANA, "until_us": until_us, "reason": "Cleaning"},
        out_of_service={"by": ANA, "reason": "Repair"},
    )
    [hidden] = client.follow_alarms(with_hidden=True).next(5).changed
    assert hidden.activation is None
    assert (hidden.shelved.until, hidden.shelved.reason) == (until, "Cleaning")
    assert hidden.out_of_service.by.name == "Ana"
    plant.alarm_results = [DONE]
    client.acknowledge(hidden)
    [seen] = plant.asked[-1].acknowledge.alarms
    assert (seen.alarm, seen.seq) == (7, 0)


def test_the_list_is_there_while_another_thread_waits(plant, client, active):
    plant.alarms[2] = active(2, 6)
    alarms = client.follow_alarms()
    thread = threading.Thread(target=lambda: list(alarms))
    thread.start()
    while not alarms.list:
        time.sleep(0.01)
    assert ids(alarms.list) == [2]
    client.close()
    thread.join(5)
    assert not thread.is_alive()


def test_what_is_done_with_them(plant, client):
    conflict = {"code": "CONFLICT", "message": "it is active again"}
    plant.alarm_results = [DONE, BEFORE, {"error": conflict}]
    with pytest.raises(cokuyo.AlarmsError) as caught:
        client.acknowledge([(1, 5), (2, 6), (3, 7)], comment="On my way")
    [(number, why)] = caught.value.refused
    assert (number, why.code) == (3, "CONFLICT")
    asked = plant.asked[-1].acknowledge
    assert [(seen.alarm, seen.seq) for seen in asked.alarms] == [(1, 5), (2, 6), (3, 7)]
    assert asked.comment == "On my way"

    plant.alarm_results = [DONE]
    client.shelve(4, timedelta(hours=1), "Cleaning")
    asked = plant.asked[-1].shelve
    assert (asked.alarms, asked.duration_ms, asked.reason) == (
        [4],
        3_600_000,
        "Cleaning",
    )
    client.unshelve(4)
    assert plant.asked[-1].unshelve.alarms == [4]
    client.take_out_of_service([5], "Repair")
    assert plant.asked[-1].take_out_of_service.reason == "Repair"
    client.put_back_in_service([5])
    assert plant.asked[-1].put_back_in_service.alarms == [5]
    plant.is_silent = True
    with pytest.raises(cokuyo.WriteUnknownError):
        client.unshelve([4], give_up_after=0.1)


def test_what_cannot_be_is_said(client):
    with pytest.raises(cokuyo.InvalidError):
        client.follow_alarms(min_priority="urgent")
    with pytest.raises(cokuyo.InvalidError):
        client.unshelve(range(10_001))
    client.unshelve([])
