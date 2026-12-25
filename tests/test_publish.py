"""What a driver publishes is stored once, whatever happens to the connection."""

import pytest

import cokuyo
from plant import error
from script import SOON, later, unavailable


def test_what_was_cut_is_sent_again_only_if_it_is_not_stored(script, oven):
    line = script.enter(4)
    published = []
    for number in range(5, 9):
        published.append(later(oven.publish, 7, number))
        assert line.published() == (number, number)
    line.stored(5)
    published.pop(0).result(SOON)
    line.drop()

    # It stored one more before the cut.
    line = script.enter(6)
    published.pop(0).result(SOON)
    # The server marked the variable.
    assert line.published() == (7, "quality")
    assert line.published() == (8, 7)
    assert line.published() == (9, 8)
    for number in (7, 8, 9):
        line.stored(number)
    for one in published:
        one.result(SOON)


def test_one_that_is_refused_gives_its_number_to_the_next(script, oven):
    line = script.enter(0)
    published = []
    for number in range(1, 5):
        published.append(later(oven.publish, 7, number))
        line.published()
    line.stored(1)
    line.not_stored(2, error("PERMISSION_DENIED", "not in the table"))
    line.not_stored(3, unavailable())
    line.not_stored(4, unavailable())
    assert line.published() == (2, 3)
    assert line.published() == (3, 4)
    # The disk fails now, and nothing is lost.
    line.not_stored(2, unavailable(retry_after_ms=20))
    line.not_stored(3, unavailable())
    assert line.published() == (2, 3)
    assert line.published() == (3, 4)
    line.stored(2)
    line.stored(3)
    for one in (0, 2, 3):
        published[one].result(SOON)
    with pytest.raises(cokuyo.ServerError) as info:
        published[1].result(SOON)
    assert info.value.code == "PERMISSION_DENIED"


def test_what_waits_too_long_says_whether_it_may_be_stored(script, oven):
    line = script.enter(0)
    unknown = later(oven.publish, 7, 1, give_up_after=0.2)
    line.published()
    with pytest.raises(cokuyo.WriteUnknownError):
        unknown.result(SOON)
    line.stored(1)
    refused = later(oven.publish, 7, 2, give_up_after=0.5)
    line.published()
    line.not_stored(2, unavailable())
    with pytest.raises(cokuyo.ServerError) as info:
        refused.result(SOON)
    assert info.value.code == "UNAVAILABLE"
    line.drop()
    script.next_line()
    not_sent = later(oven.publish, 7, 3, give_up_after=0.2)
    with pytest.raises(cokuyo.NotConnectedError):
        not_sent.result(SOON)


def test_a_path_is_asked_once_and_again_when_its_variable_is_gone(script, oven):
    line = script.enter(0)
    first = later(oven.publish_all, {"/a": 1, "/b": 2})
    number, asked = line.asked("read_values")
    assert asked.paths == ["/a", "/b"]
    line.open(number, [(7, 0), (8, 0)], what="read_values")
    readings = line.hear().publish.integrations[0].readings
    assert [one.variable for one in readings] == [7, 8]
    line.stored(1)
    first.result(SOON)

    removed = later(oven.publish_all, {"/a": 1, "/b": 2})
    line.published()
    line.stored(2, unknown_variables=[8])
    with pytest.raises(cokuyo.ServerError, match="the others are stored") as info:
        removed.result(SOON)
    assert info.value.target == "/b"

    missing = later(oven.publish, "/b", 1)
    number, asked = line.asked("read_values")
    assert asked.paths == ["/b"]
    line.open(number, [(0, None)], what="read_values")
    with pytest.raises(cokuyo.ServerError) as info:
        missing.result(SOON)
    assert info.value.code == "NOT_FOUND"


def test_commands_are_taken_again_after_a_cut(script, oven):
    line = script.enter(0)
    commands = later(oven.commands, ["/target", "/other"])
    number, asked = line.asked("subscribe")
    assert asked.WhichOneof("mode") == "commands"
    line.open(number, [(7, 0), (8, 0)], 3)
    commands = commands.result(SOON)
    line.update(asked.subscription, 4, [(7, 30), (7, 40)])
    first, second = commands.next(SOON), commands.next(SOON)
    assert (first.name, first.value.data) == ("/target", 30)
    answered = later(first.applied)
    number, applied = line.published()
    assert (number, applied.seq, applied.applied) == (1, 4, True)
    line.drop()

    failed = later(second.failed, "the arm is blocked")
    line = script.enter(0)
    number, asked = line.asked("subscribe")
    assert asked.ids == [7, 8]
    line.open(number, [(7, 0), (8, 0)], 5)
    assert line.published() == (1, applied)
    number, refused = line.published()
    assert (number, refused.failure) == (2, "the arm is blocked")
    line.stored(1)
    line.stored(2)
    answered.result(SOON)
    failed.result(SOON)

    line.update(asked.subscription, 6, [], removed=[7, 8])
    for _ in range(2):
        assert isinstance(commands.next(SOON), cokuyo.Lost)
    with pytest.raises(cokuyo.NothingLeftError):
        commands.next(SOON)


def test_one_that_is_replaced_leaves_its_place(script, oven):
    line = script.enter(0)
    pending = later(oven.publish, 7, 1)
    line.published()
    line.goodbye("REPLACED")
    with pytest.raises(cokuyo.WriteUnknownError):
        pending.result(SOON)
    with pytest.raises(cokuyo.ReplacedError):
        oven.publish(7, 2)
    assert oven.connection.state == "lost"
    assert isinstance(oven.connection.error, cokuyo.ReplacedError)
    assert script.is_left_alone(1.5)


def test_one_that_is_revoked_stops(script, oven):
    line = script.enter(0)
    stored = later(oven.publish, 7, 1)
    line.published()
    line.stored(1)
    stored.result(SOON)
    line.goodbye("UNAVAILABLE", unavailable())
    # It connects again by itself, with nothing to say but what it had given.
    line = script.enter(1)
    assert line.published() == (2, "quality")
    script.refuse = error("UNAUTHENTICATED", "it was revoked")
    line.goodbye("REVOKED")
    while oven.connection.state == "open":
        pass
    with pytest.raises(cokuyo.ServerError) as info:
        oven.publish(7, 3)
    assert info.value.code == "UNAUTHENTICATED"
    assert script.is_left_alone(1.5)
