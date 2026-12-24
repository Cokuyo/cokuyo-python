"""Following variables."""

import logging
import threading
import time

import pytest

import cokuyo
from cokuyo import Batch, Gap, Lost, Start, Update


def test_the_last_value(plant, client):
    with client.follow(["/north/speed", 2], interval=0) as line:
        first = [line.next(5), line.next(5)]
        assert {news.name for news in first} == {"/north/speed", 2}
        assert all(isinstance(news, Update) and news.is_current for news in first)
        assert line.next(0.05) is None
        plant.set(1, 11)
        assert line.next(5).value.data == 11
        plant.remove(1)
        lost = line.next(5)
        assert isinstance(lost, Lost)
        assert (lost.name, lost.error.code) == ("/north/speed", "NOT_FOUND")
        plant.remove(2)
        assert isinstance(line.next(5), Lost)
        with pytest.raises(cokuyo.NothingLeftError):
            next(line)


def test_a_cut_is_shown_and_logged(plant, client, caplog):
    caplog.set_level(logging.INFO, "cokuyo")
    line = client.follow("/north/speed")
    assert next(line).is_current
    assert client.connection.state == "open"
    plant.is_down = True
    plant.cut()
    news = line.next(5)
    assert not news.is_current
    assert news.value.data == 10
    plant.values[1].data.int_value = 12
    plant.is_down = False
    news = line.next(20)
    assert news.is_current
    assert news.value.data == 12
    warnings = [log for log in caplog.records if log.levelno == logging.WARNING]
    assert any("no connection" in log.getMessage() for log in warnings)


def test_every_change_also_after_a_cut(plant, client):
    with client.follow_every(["/north/speed", 2]) as every:
        start = every.next(5)
        assert isinstance(start, Start)
        assert [reading.id for reading in start.readings] == [1, 2]
        stored = client.write(1, 11)
        batch = every.next(5)
        assert isinstance(batch, Batch)
        assert (batch.seq, every.last_seq) == (stored.seq, stored.seq)
        [change] = batch.changes
        assert (change.name, change.id) == ("/north/speed", 1)
        assert (change.write_id, change.is_late) == (stored.write_id, False)
        plant.is_down = True
        plant.cut()
        plant.set(1, 12)
        plant.set(1, 9, late=True)
        plant.is_down = False
        after = [every.next(20), every.next(5)]
        assert [batch.changes[0].value.data for batch in after] == [12, 9]
        assert [batch.changes[0].is_late for batch in after] == [False, True]
        assert after[0].changes[0].write_id is None


def test_goes_on_after_a_restart(plant, client):
    for value in range(5):
        plant.set(1, value)
    with client.follow_every(1, after=3) as every:
        assert every.last_seq == 3
        assert [every.next(5).seq, every.next(5).seq] == [4, 5]
    plant.first_kept = 4
    with client.follow_every(1, after=3) as every:
        assert every.next(5) == Gap(4)
        assert every.next(5).seq == 5


def test_none_is_followed_when_one_cannot_be(client):
    for follow in (client.follow, client.follow_every):
        with pytest.raises(cokuyo.VariablesError) as caught:
            follow(["/north/speed", "/north/none"])
        [(name, error)] = caught.value.refused
        assert (name, error.code) == ("/north/none", "NOT_FOUND")
        with pytest.raises(cokuyo.InvalidError):
            follow([])


@pytest.mark.parametrize("what", ["line", "client"])
def test_closing_it_from_another_thread_ends_the_for(plant, what):
    with plant.connect() as client:
        line = client.follow(1)
        seen = []
        thread = threading.Thread(target=lambda: seen.extend(line))
        thread.start()
        while not seen:
            time.sleep(0.01)
        {"line": line, "client": client}[what].close()
        thread.join(5)
        assert not thread.is_alive()
        assert len(seen) == 1
        with pytest.raises(cokuyo.ClosedError):
            line.next()
        assert list(line) == []


def test_what_is_closed_is_no_longer_followed(plant, client):
    def followed():
        return sum(len(line.subscriptions) for line in plant.lines)

    first, second = client.follow(1), client.follow_every(1)
    assert followed() == 2
    first.close()
    del second
    until = time.monotonic() + 5
    while followed() and time.monotonic() < until:
        time.sleep(0.01)
    assert followed() == 0
