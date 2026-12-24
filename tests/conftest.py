"""What the tests share."""

import sys
from pathlib import Path

import pytest

import cokuyo

PROTO = Path(__file__).parent.parent / "proto"


@pytest.fixture(scope="session")
def _messages(tmp_path_factory):
    """Write the messages of the protocol from its definitions."""
    from grpc_tools import protoc  # noqa: PLC0415

    folder = tmp_path_factory.mktemp("messages")
    files = [str(file) for file in PROTO.glob("cokuyo/v1/*.proto")]
    files += [str(file) for file in PROTO.glob("google/api/*.proto")]
    includes = [f"-I{PROTO}", f"-I{Path(protoc.__file__).parent / '_proto'}"]
    assert protoc.main(["protoc", *includes, f"--python_out={folder}", *files]) == 0
    sys.path.insert(0, str(folder))
    # They are in the package `cokuyo.v1`.
    cokuyo.__path__.append(str(folder / "cokuyo"))


@pytest.fixture
def plant(_messages):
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
