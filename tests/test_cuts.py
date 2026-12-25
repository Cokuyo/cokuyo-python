"""What happens to what a program asks when the connection fails."""

import threading
import time

import pytest

import cokuyo
from cokuyo import _live
from script import SOON, current, later, unavailable


def written(line):
    number, write = line.asked("write_values")
    return number, write.write_id, write.values[0].data.int_value


def test_a_write_that_was_cut_is_sent_again_with_its_number_and_in_order(
    script, person
):
    first = later(person.write, 7, 50)
    line = script.enter()
    _, number_of_first, _ = written(line)
    second = later(person.write, 7, 60)
    _, number_of_second, _ = written(line)
    assert number_of_first != number_of_second
    line.drop()

    line = script.enter()
    for write_id, value, seq in [(number_of_first, 50, 7), (number_of_second, 60, 8)]:
        number, again, sent = written(line)
        assert (again, sent) == (write_id, value)
        line.stored_write(number, seq)
    assert first.result(SOON) == cokuyo.Stored(7, number_of_first)
    assert second.result(SOON).seq == 8


def test_a_write_that_was_refused_is_not_sent_again(script, person):
    refused = later(person.write, 7, 50)
    line = script.enter()
    number, *_ = written(line)
    line.reply(number, error=unavailable())
    with pytest.raises(cokuyo.ServerError) as info:
        refused.result(SOON)
    assert info.value.code == "UNAVAILABLE"
    later(person.write, 7, 60)
    assert written(line)[2] == 60


def test_nobody_knows_of_a_write_without_an_answer(script, person):
    unanswered = later(person.write, 7, 1, give_up_after=0.3)
    line = script.enter()
    written(line)
    with pytest.raises(cokuyo.WriteUnknownError):
        unanswered.result(SOON)
    line.drop()

    # The second time, a fault says nothing of the first.
    cut = later(person.write, 7, 1)
    line = script.enter()
    written(line)
    line.drop()
    line = script.enter()
    number, *_ = written(line)
    line.reply(number, error=unavailable())
    with pytest.raises(cokuyo.WriteUnknownError):
        cut.result(SOON)


def test_what_never_left_was_not_done(script, person):
    write = later(person.write, 7, 1, give_up_after=0.3)
    script.next_line()
    with pytest.raises(cokuyo.NotConnectedError):
        write.result(SOON)


def test_a_write_that_nobody_waits_for_is_not_sent_again(script, person):
    left = later(person.write, 7, 50, give_up_after=0.2)
    line = script.enter()
    written(line)
    with pytest.raises(cokuyo.WriteUnknownError):
        left.result(SOON)
    line.drop()
    later(person.write, 7, 60)
    assert written(script.enter())[2] == 60


def test_what_was_late_while_the_machine_slept_is_not_sent(script, person, monkeypatch):
    write = later(person.write, 7, 50)
    line = script.next_line()
    line.hello()
    clock = _live.now
    monkeypatch.setattr(_live, "now", lambda: clock() + 3600)
    line.welcome()
    with pytest.raises(cokuyo.NotConnectedError):
        write.result(SOON)
    assert line.is_silent()


def test_a_read_is_asked_again_and_keeps_the_order(script, person):
    read = later(person.read, ["/a", 2, "/c"])
    line = script.enter()
    line.asked("read_values")
    line.drop()
    line = script.enter()
    number, asked = line.asked("read_values")
    assert (asked.ids, asked.paths) == ([2], ["/a", "/c"])
    # First the ids and then the paths.
    line.open(number, [(2, 20), (1, 10), (3, 30)], what="read_values")
    found = read.result(SOON)
    assert [(one.name, one.id, one.value.data) for one in found] == [
        ("/a", 1, 10),
        (2, 2, 20),
        ("/c", 3, 30),
    ]


def test_a_large_read_is_several_requests(script, person):
    read = later(person.read, range(1, 25_001))
    line = script.enter()
    for size in (10_000, 10_000, 5_000):
        number, asked = line.asked("read_values")
        assert len(asked.ids) == size
        line.open(number, [(id_, 0) for id_ in asked.ids], what="read_values")
    assert [one.id for one in read.result(SOON)] == [*range(1, 25_001)]


def test_only_so_many_requests_wait_at_the_same_time(script, person):
    writes = [later(person.write, 7, value) for value in range(100)]
    line = script.enter()
    waiting = [written(line)[0] for _ in range(60)]
    assert line.is_silent()
    for done in range(100):
        line.stored_write(waiting[done], done + 1)
        if done < 40:
            waiting.append(written(line)[0])
    for write in writes:
        write.result(SOON)


def test_what_is_too_large_is_said_and_the_rest_goes_on(script, person):
    large = later(person.write, 7, "x" * 2000)
    line = script.enter(max_message_bytes=1000)
    with pytest.raises(cokuyo.InvalidError, match="1000 at most"):
        large.result(SOON)
    small = later(person.write, 7, 1)
    line.stored_write(written(line)[0], 3)
    assert small.result(SOON).seq == 3


def follow(script, client, **more):
    """Follow the variable 7, which has 20."""
    following = later(client.follow, 7, **more)
    line = script.enter()
    number, asked = line.asked("subscribe")
    line.open(number, [(7, 20)])
    following = following.result(SOON)
    assert following.next(SOON).value.data == 20
    return following, line, asked.subscription


def test_a_slow_program_gets_only_the_last_value(script, person):
    following, line, number = follow(script, person)
    for value in range(500):
        line.update(number, value + 1, [(7, value)])
    read = later(person.read, 7)
    line.open(line.asked("read_values")[0], [(7, 499)], what="read_values")
    read.result(SOON)
    assert following.next(SOON).value.data == 499
    assert following.next(0) is None


def test_the_interval_is_asked_for_each_time(script, person):
    following = later(person.follow, 7, interval=0.5)
    line = script.enter()
    line.asked("subscribe")
    line.drop()
    line = script.enter()
    number, asked = line.asked("subscribe")
    assert asked.latest.interval_ms == 500
    line.open(number, [(7, 1)])
    following.result(SOON).close()


def test_many_variables_are_asked_for_in_parts(script, person):
    following = later(person.follow, range(1, 20_002))
    line = script.enter()
    number, asked = line.asked("subscribe")
    assert len(asked.ids) == 10_000
    line.open(number, [(id_, 0) for id_ in asked.ids])
    for size in (10_000, 1):
        number, more = line.asked("add_variables")
        assert (more.subscription, len(more.ids)) == (asked.subscription, size)
        line.open(number, [(id_, 0) for id_ in more.ids], what="add_variables")
    following = following.result(SOON)
    found = [following.next(SOON).id for _ in range(20_001)]
    assert found == [*range(1, 20_002)]


def test_following_begins_in_time_or_not_at_all(script, person):
    following = later(person.follow, 7, give_up_after=0.3)
    line = script.enter()
    number, asked = line.asked("subscribe")
    with pytest.raises(cokuyo.NoAnswerError):
        following.result(SOON)
    # It opens late, when nobody wants it.
    line.open(number, [(7, 1)])
    assert line.asked("unsubscribe")[1].subscription == asked.subscription


def test_nothing_connects_again_when_nobody_needs_it(script, person):
    following, line, number = follow(script, person)
    following.close()
    assert line.asked("unsubscribe")[1].subscription == number
    line.drop()
    assert script.is_left_alone(1.5)
    assert person.connection.state == "idle"


def follow_every(script, client):
    following = later(client.follow_every, 7)
    line = script.enter()
    number, asked = line.asked("subscribe")
    assert not asked.every.HasField("after_seq")
    line.open(number, [(7, 20)], 100)
    following = following.result(SOON)
    assert isinstance(following.next(SOON), cokuyo.Start)
    return following, line, asked.subscription


def test_every_change_arrives_once_although_a_batch_is_cut(script, person):
    following, line, number = follow_every(script, person)
    line.update(number, 101, [(7, 1)])
    line.update(number, 102, [(7, 2)], more=True)
    line.drop()
    line = script.enter()
    request, asked = line.asked("subscribe")
    assert asked.every.after_seq == 101
    line.open(request, [(7, 3)], 101)
    line.update(asked.subscription, 102, [(7, 2)], more=True)
    line.update(asked.subscription, 102, [(7, 3)])
    found = [following.next(SOON) for _ in range(2)]
    assert [one.seq for one in found] == [101, 102]
    assert [change.value.data for change in found[1].changes] == [2, 3]
    assert following.last_seq == 102


def test_a_slow_program_makes_the_server_wait_and_misses_nothing(script, person):
    following, line, number = follow_every(script, person)
    # There is room for 50,000 changes.
    many = [(7, value) for value in range(10_000)]
    for seq in range(101, 109):
        line.update(number, seq, many)
    assert line.asked("unsubscribe")[1].subscription == number
    for seq in range(101, 104):
        assert following.next(SOON).seq == seq
    assert line.is_silent()
    assert following.next(SOON).seq == 104
    request, asked = line.asked("subscribe")
    # The one too many is kept, and those that were on their way are not.
    assert asked.every.after_seq == 106
    line.open(request, [(7, 0)], 106)
    line.update(asked.subscription, 107, [(7, 1)])
    assert [following.next(SOON).seq for _ in range(3)] == [105, 106, 107]


@pytest.mark.parametrize("reason", ["SHUTTING_DOWN", "PERMISSIONS_CHANGED"])
def test_a_server_that_stops_is_looked_for_at_once(script, person, reason):
    following, line, _ = follow(script, person)
    begun = time.monotonic()
    line.goodbye(reason)
    line = script.enter()
    line.open(line.asked("subscribe")[0], [(7, 20)])
    assert time.monotonic() - begun < 0.5
    following.close()


def test_a_server_that_says_nothing_is_taken_for_dead(script, person):
    later(person.read, 7)
    line = script.next_line()
    line.hello()
    line.welcome(ping=100)
    line.asked("read_values")
    for _ in range(8):
        line.say(ping={})
        assert line.hear().WhichOneof("message") == "pong"
        time.sleep(0.1)
    begun = time.monotonic()
    script.enter()
    assert 0.2 < time.monotonic() - begun < 5


def test_a_server_that_is_starting_is_waited_for(script, person):
    following = later(person.follow, 7)
    line = script.next_line()
    line.hello()
    line.goodbye("UNAVAILABLE", unavailable())
    line = script.enter()
    number, _ = line.asked("subscribe")
    line.reply(number, error=unavailable(retry_after_ms=50))
    line.asked("unsubscribe")
    number, _ = line.asked("subscribe")
    line.open(number, [(7, 1)])
    assert following.result(SOON).next(SOON).value.data == 1


def test_what_is_not_of_the_protocol_is_another_cut(script, person):
    write = later(person.write, 7, 50)
    line = script.enter()
    written(line)
    script.do(line.socket.send_bytes(b"\xff\xff"))
    line = script.enter()
    written(line)
    line.reply(999, write_values={"seq": 1})
    line = script.enter()
    line.stored_write(written(line)[0], 4)
    assert write.result(SOON).seq == 4


def test_a_client_that_is_closed_ends_everything(script):
    client = script.connect()
    following, line, _ = follow(script, client)
    write = later(client.write, 7, 1)
    written(line)
    client.close()
    with pytest.raises(cokuyo.WriteUnknownError):
        write.result(SOON)
    with pytest.raises(cokuyo.ClosedError):
        following.next(SOON)
    with pytest.raises(cokuyo.ClosedError):
        client.read(7)
    while line.hear() is not None:
        pass


def test_nothing_stays_when_a_program_forgets_its_client(script):
    follow_and_forget = follow(script, script.connect())
    line = follow_and_forget[1]
    del follow_and_forget
    while line.hear() is not None:
        pass
    names = [one.name for one in threading.enumerate()]
    assert names.count("cokuyo") == 1


def test_a_variable_named_twice_is_followed_once(script, person):
    following = later(person.follow, ["/a", 7])
    line = script.enter()
    number, asked = line.asked("subscribe")
    line.say(
        reply={
            "request_id": number,
            "subscribe": {"variables": [current(7, 1), current(7, 1)]},
        }
    )
    following = following.result(SOON)
    line.update(asked.subscription, 1, [(7, 2)])
    names = set()
    while len(names) < 2:
        news = following.next(SOON)
        if news.value.data == 2:
            names.add(news.name)
    assert names == {"/a", 7}
    line.update(asked.subscription, 2, [], removed=[7])
    assert {following.next(SOON).name for _ in range(2)} == {"/a", 7}
    with pytest.raises(cokuyo.NothingLeftError):
        following.next(SOON)
