"""What happened in the plant."""

from datetime import datetime, timedelta, timezone

import pytest

import cokuyo
from cokuyo import ChainProblem, Event, EventAuthor, EventObject, Verified


def at(seconds):
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)


@pytest.fixture
def events(client):  # noqa: ARG001
    """Give the messages of the events, once they are made."""
    from cokuyo.v1 import events_pb2  # noqa: PLC0415

    return events_pb2


def test_says_who_did_what(plant, client, events):
    plant.pages = [
        events.ReadEventsResponse(
            events=[
                events.Event(
                    category="EVENT_CATEGORY_ACTION",
                    kind="write",
                    time_us=2_000_000,
                    author=events.EventAuthor(
                        kind="EVENT_AUTHOR_KIND_SERVICE_ACCOUNT",
                        id=4,
                        name="line",
                        place="EVENT_PLACE_SDK",
                    ),
                    path="/north/speed",
                    variable=7,
                    object=events.EventObject(kind="setting", name="a.b"),
                    before="20.5",
                    after="9007199254740993",
                    details='{"name":"x"}',
                    refused="PERMISSION_DENIED",
                    times=2,
                    seq=11,
                    journal="EVENT_JOURNAL_AUDIT",
                    number=9,
                    hash="ab",
                )
            ]
        )
    ]
    found = client.events(
        start="2026-12-01",
        end=at(60),
        time_zone="America/Bogota",
        categories=["alarm", "action"],
        kinds={"write"},
        path="/north",
        min_priority="high",
        account=4,
        integration=3,
        oldest_first=True,
        limit=5,
    )
    author = EventAuthor("service_account", 4, "line", "sdk", None, None, None)
    assert found == (
        Event(
            category="action",
            kind="write",
            time=at(2),
            happened=None,
            author=author,
            path="/north/speed",
            variable=7,
            folder=None,
            alarm=None,
            priority=None,
            message=None,
            object=EventObject("setting", None, "a.b"),
            before=20.5,
            after=9007199254740993,
            details={"name": "x"},
            refused="PERMISSION_DENIED",
            times=2,
            failure=None,
            seq=11,
            journal="audit",
            number=9,
            hash="ab",
        ),
    )
    assert sorted(plant.asked[-1]) == [
        ("account", "4"),
        ("categories", "EVENT_CATEGORY_ACTION"),
        ("categories", "EVENT_CATEGORY_ALARM"),
        ("from", "2026-12-01"),
        ("integration", "3"),
        ("kinds", "write"),
        ("min_priority", "ALARM_PRIORITY_HIGH"),
        ("order", "EVENT_ORDER_OLDEST_FIRST"),
        ("page_size", "5"),
        ("path", "/north"),
        ("time_zone", "America/Bogota"),
        ("to", "1970-01-01T00:01:00+00:00"),
    ]


def test_a_page_without_events_is_not_the_end(plant, client, events):
    def page(*numbers, following=""):
        found = [events.Event(number=number) for number in numbers]
        return events.ReadEventsResponse(events=found, next_cursor=following)

    plant.pages = [page(3, 2, following="1"), page(following="2"), page(1)]
    assert [event.number for event in client.events()] == [3, 2, 1]
    assert [event.number for event in client.events(limit=2)] == [3, 2]
    with client.event_pages(kinds=["login"]) as pages:
        assert [len(page) for page in pages] == [2, 0, 1]
    assert ("kinds", "login") in plant.asked[-1]


def test_downloads_them(plant, client, tmp_path):
    plant.file = [b"time,kind\n"]
    path = tmp_path / "events.csv"
    client.download_events(categories=["access"], format="parquet").save(path)
    assert path.read_bytes() == b"time,kind\n"
    assert sorted(plant.asked[-1]) == [
        ("categories", "EVENT_CATEGORY_ACCESS"),
        ("format", "HISTORY_FORMAT_PARQUET"),
    ]


def test_checks_a_chain(plant, client, events):
    plant.pages = [
        events.VerifyEventsResponse(
            after="0_00", entries=5, last="5_ab", last_us=1_000_000, complete=True
        )
    ]
    assert client.verify_events() == Verified("0_00", 5, "5_ab", at(1), None)
    problem = events.EventChainProblem(
        kind="EVENT_CHAIN_PROBLEM_KIND_CHANGED", first=4, last=4, message="changed"
    )
    plant.pages = [events.VerifyEventsResponse(after="3_ab", problem=problem)]
    verified = client.verify_events("operation", since="3_ab")
    assert verified.problem == ChainProblem("changed", 4, 4, "changed")
    assert sorted(plant.asked[-1]) == [
        ("after", "3_ab"),
        ("journal", "EVENT_JOURNAL_OPERATION"),
    ]


@pytest.mark.parametrize(
    "wrong",
    [
        {"limit": 0},
        {"kinds": "write"},
        {"categories": ["weather"]},
        {"categories": ["unspecified"]},
        {"min_priority": "HIGH"},
    ],
)
def test_says_what_is_wrong_before_asking(plant, client, wrong):
    asked = len(plant.asked)
    with pytest.raises(cokuyo.InvalidError):
        client.events(**wrong)
    with pytest.raises(cokuyo.InvalidError):
        client.verify_events("both")
    with pytest.raises(TypeError):
        client.events(color="red")
    assert len(plant.asked) == asked
