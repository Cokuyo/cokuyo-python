"""What variables had in the past."""

from datetime import date, datetime, timedelta, timezone

import pytest

import cokuyo
from cokuyo import HistoryGap, HistoryInterval, Past, Quality


def at(seconds):
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)


@pytest.fixture
def history(client):  # noqa: ARG001
    """Give the messages of the history, once they are made."""
    from cokuyo.v1 import history_pb2  # noqa: PLC0415

    return history_pb2


def test_gives_intervals(plant, client, history):
    from plant import data  # noqa: PLC0415

    plant.pages = [
        history.ReadHistoryResponse(
            series=[
                history.HistorySeries(
                    variable=7,
                    path="/north/speed",
                    intervals=[
                        history.HistoryInterval(
                            start_us=1_000_000,
                            end_us=3_000_000,
                            changes=4,
                            valued_us=2_000_000,
                            good_us=1,
                            average=1.5,
                            max=data(2).data,
                            last=data(1).data,
                            last_quality="QUALITY_BAD",
                            last_reason="REASON_STALE",
                        )
                    ],
                )
            ],
            interval="1d",
            since_us=1_000_000,
            gaps=[history.HistoryGap(from_us=0, to_us=1_000_000)],
            to_us=9_000_000,
            time_zone="America/Bogota",
        )
    ]
    bogota = timezone(timedelta(hours=-5))
    past = client.history(
        ["/north/speed", 7],
        date(2026, 12, 1),
        datetime(2026, 12, 19, 4, 30, tzinfo=bogota),
        every="1d",
        points=20,
        time_zone="America/Bogota",
    )
    day = HistoryInterval(
        start=at(1),
        end=at(3),
        changes=4,
        valued=timedelta(seconds=2),
        good=timedelta(microseconds=1),
        average=1.5,
        min=None,
        max=2,
        last=1,
        quality=Quality.BAD,
        reason="STALE",
    )
    series = cokuyo.HistorySeries(7, "/north/speed", None, (), (day,))
    assert past == Past(
        series=(series,),
        interval="1d",
        since=at(1),
        gaps=(HistoryGap(at(0), at(1)),),
        start=at(0),
        end=at(9),
        time_zone="America/Bogota",
    )
    assert sorted(plant.asked[-1]) == [
        ("from", "2026-12-01"),
        ("ids", "7"),
        ("interval", "1d"),
        ("max_points", "20"),
        ("paths", "/north/speed"),
        ("time_zone", "America/Bogota"),
        ("to", "2026-12-19T04:30:00-05:00"),
    ]


def test_gives_every_value_in_pages(plant, client, history):
    from plant import data  # noqa: PLC0415

    def page(value, **more):
        series = history.HistorySeries(variable=7, values=[data(value)], **more)
        return history.ReadHistoryResponse(series=[series], to_us=9_000_000)

    plant.pages = [page(1, before=data(0)), page(2)]
    plant.pages[0].next_cursor = "1"
    pages = list(client.history_values(7, "2026-12-01"))
    assert [page.series[0].values[0].data for page in pages] == [1, 2]
    assert [page.series[0].before is None for page in pages] == [False, True]
    assert ("to", "1970-01-01T00:00:09.000000Z") in plant.asked[-1]


def test_saves_only_a_whole_file(plant, client, tmp_path):
    plant.file = [b"time,id\n", b"1,7\n"]
    path = tmp_path / "december.csv"
    client.download_history(["/a", "/b"], "2026-12-01", every="1h").save(path)
    assert path.read_bytes() == b"time,id\n1,7\n"
    assert ("format", "HISTORY_FORMAT_CSV") in plant.asked[-1]
    assert ("paths", "/b") in plant.asked[-1]

    plant.file = [b"time,id\n", None]
    with pytest.raises(cokuyo.NotConnectedError):
        client.download_history("/a", "2026-12-01").save(path)
    assert path.read_bytes() == b"time,id\n1,7\n"
    assert list(tmp_path.iterdir()) == [path]


def test_what_is_closed_has_no_end(plant, client):
    plant.file = [b"time,id\n", b"1,7\n"]
    file = client.download_history("/a", "2026-12-01")
    pages = client.history_values("/a", "2026-12-01")
    client.close()
    for closed in (file, pages):
        with pytest.raises(cokuyo.ClosedError):
            next(closed)


def test_says_what_is_wrong(plant, client):
    from plant import error  # noqa: PLC0415

    with pytest.raises(cokuyo.InvalidError, match="time zone"):
        client.history("/a", datetime(2026, 12, 1))  # noqa: DTZ001
    with pytest.raises(cokuyo.InvalidError, match="parquet"):
        client.download_history("/a", "2026-12-01", format="xlsx")
    assert plant.asked == [] or all(not isinstance(one, list) for one in plant.asked)
    plant.pages = [error("PERMISSION_DENIED", "no")]
    with pytest.raises(cokuyo.ServerError) as caught:
        client.history("/a", "2026-12-01")
    assert caught.value.code == "PERMISSION_DENIED"
