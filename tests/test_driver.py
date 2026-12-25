"""The program of an External driver."""

from datetime import datetime, timedelta, timezone

import pytest

import cokuyo
from cokuyo import Command, Quality

TIME = datetime(2023, 11, 14, 22, 13, 20, 123456, tzinfo=timezone.utc)


@pytest.fixture
def driver(plant):
    with plant.connect_driver() as driver:
        yield driver


def readings(publish):
    return list(publish.integrations[0].readings)


def test_publishes_values_and_qualities(plant, driver):
    driver.publish("/north/speed", 12, time=TIME)
    driver.publish_all(
        {"/north/speed": 13, "/north/running": False},
        quality=Quality.BAD,
        reason="COMMUNICATION_FAILURE",
        late=True,
    )
    driver.set_quality([1, 2], Quality.UNCERTAIN)
    one, several, quality = plant.published
    (speed,) = readings(one)
    assert (speed.variable, speed.value.data.int_value) == (1, 12)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    micros = (TIME - epoch) // timedelta(microseconds=1)
    assert speed.value.source_time_us == micros
    assert not one.backfill
    assert several.backfill
    assert [reading.variable for reading in readings(several)] == [1, 2]
    bad = readings(several)[0].value
    assert (bad.quality, bad.reason) == (3, 2)
    assert [reading.quality.quality for reading in readings(quality)] == [2, 2]


def test_says_what_cannot_be_published(plant, driver):
    from plant import error  # noqa: PLC0415

    with pytest.raises(cokuyo.ServerError) as caught:
        driver.publish("/north/none", 1)
    assert (caught.value.code, caught.value.target) == ("NOT_FOUND", "/north/none")
    with pytest.raises(cokuyo.InvalidError, match="there is no reason"):
        driver.publish(1, 1, quality=Quality.BAD, reason="TIRED")
    with pytest.raises(cokuyo.InvalidError, match="needs no reason"):
        driver.publish(1, 1, reason="STALE")
    plant.refuse = error("PERMISSION_DENIED", "it is not in the table")
    with pytest.raises(cokuyo.ServerError, match="not in the table"):
        driver.publish(1, 1)


def test_goes_on_after_a_cut(plant, driver):
    driver.publish(1, 12)
    plant.cut()
    driver.publish(1, 13)
    _, again, last = plant.published
    assert readings(again)[0].quality.quality == 1
    assert readings(last)[0].value.data.int_value == 13
    plant.is_silent = True
    with pytest.raises(cokuyo.WriteUnknownError):
        driver.publish(1, 14, give_up_after=0.2)


def test_takes_commands_and_answers_them(plant, driver):
    with driver.commands("/north/speed") as commands:
        assert commands.next(timeout=0.05) is None
        plant.set(1, 30, write_id=99)
        plant.set(1, 40)
        first = commands.next()
        assert isinstance(first, Command)
        assert (first.name, first.id, first.value.data) == ("/north/speed", 1, 30)
        first.applied()
        with pytest.raises(cokuyo.InvalidError, match="answered already"):
            first.failed("too late")
        next(commands).failed(ValueError("the arm is blocked"))
        applied, failed = (
            readings(publish)[0].write_result for publish in plant.published
        )
        assert (applied.applied, applied.write_id) == (True, 99)
        assert (failed.applied, failed.failure) == (False, "the arm is blocked")
        plant.remove(1)
        lost = commands.next()
        assert isinstance(lost, cokuyo.Lost)
        with pytest.raises(cokuyo.NothingLeftError):
            commands.next()
    with pytest.raises(cokuyo.VariablesError):
        driver.commands("/north/none")


def test_reads_and_follows_and_does_not_write(driver):
    assert driver.read("/north/speed").value.data == 10
    with driver.follow("/north/speed") as following:
        assert following.next().value.data == 10
    assert driver.connection.state == "open"
    assert not hasattr(driver, "write")
    driver.close()
    with pytest.raises(cokuyo.ClosedError):
        driver.publish(1, 1)
