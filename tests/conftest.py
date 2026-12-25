"""What the tests share."""

import sys
import tempfile
from pathlib import Path

import pytest
from grpc_tools import protoc

import cokuyo

PROTO = Path(__file__).parent.parent / "proto"


MESSAGES = tempfile.TemporaryDirectory(prefix="cokuyo-messages")


def write_messages(folder):
    """Write the messages of the protocol from its definitions, for the servers."""
    files = [str(file) for file in PROTO.glob("cokuyo/v1/*.proto")]
    files += [str(file) for file in PROTO.glob("google/api/*.proto")]
    includes = [f"-I{PROTO}", f"-I{Path(protoc.__file__).parent / '_proto'}"]
    assert protoc.main(["protoc", *includes, f"--python_out={folder}", *files]) == 0
    sys.path.insert(0, str(folder))
    # They are in the package `cokuyo.v1`.
    cokuyo.__path__.append(str(Path(folder) / "cokuyo"))


# The tests import them at their beginning.
write_messages(MESSAGES.name)


@pytest.fixture
def plant():
    """Start a simulated server, with three variables."""
    from plant import Plant  # noqa: PLC0415

    with Plant() as plant:
        plant.add(1, "/north/speed", 10)
        plant.add(2, "/north/running", value=True)
        plant.add(3, "/north/name", None)
        yield plant


@pytest.fixture
def client(plant):
    """Log in at the simulated server."""
    with plant.connect() as client:
        yield client


@pytest.fixture
def script():
    """Start a server that does only what the test tells it."""
    from script import Script  # noqa: PLC0415

    with Script() as script:
        yield script


@pytest.fixture
def person(script):
    """Log in at that server."""
    with script.connect() as client:
        yield client


@pytest.fixture
def oven(script):
    """Log in at that server as an External driver."""
    with cokuyo.connect_driver(script.address, token="token") as driver:
        yield driver
