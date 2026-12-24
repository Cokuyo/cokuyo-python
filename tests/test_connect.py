"""Logging in, trusting a server and processes."""

import os
import subprocess
import sys
import textwrap

import pytest

import cokuyo


def test_logs_in_as_a_program_or_a_person(plant):
    plant.connect().close()
    assert plant.asked[-1].token == "token of the line"
    client = cokuyo.connect(plant.address, email="ana@example.com", password="valves")
    assert plant.asked[-1].email == "ana@example.com"
    client.log_out()
    assert plant.asked[-1] == "logout"
    with pytest.raises(cokuyo.ClosedError):
        client.read(1)


def test_a_login_that_is_refused(plant):
    with pytest.raises(cokuyo.ServerError) as caught:
        plant.connect(token="revoked")
    assert caught.value.code == "UNAUTHENTICATED"


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"email": "ana@example.com"},
        {"password": "valves"},
        {"token": "t", "email": "ana@example.com"},
        {"token": "t", "email": "ana@example.com", "password": "valves"},
        {"token": "t", "authorities": "", "key": "00"},
        {"token": "t", "key": "00"},
        {"token": "t", "authorities": "-----BEGIN CERTIFICATE-----\n!\n"},
    ],
)
def test_ways_to_connect_that_cannot_be(arguments):
    with pytest.raises(cokuyo.InvalidError):
        cokuyo.connect("https://localhost:1", **arguments)


def test_nobody_answers():
    with pytest.raises(cokuyo.NotConnectedError):
        cokuyo.connect("http://127.0.0.1:1", token="t")
    with pytest.raises(cokuyo.InvalidError):
        cokuyo.connect("http://plant.example", token="t")


def run(plant, code):
    code = (
        f"import cokuyo\nplant = cokuyo.connect({plant.address!r}, token='t')\n{code}"
    )
    command = [sys.executable, "-W", "ignore", "-c", code]
    return subprocess.run(  # noqa: S603
        command, capture_output=True, text=True, timeout=30, check=False
    )


@pytest.mark.skipif(not hasattr(os, "fork"), reason="only in Unix")
def test_a_process_that_is_forked_connects_again(plant):
    code = textwrap.dedent(f"""
        import os
        line = plant.follow(1)
        next(line)
        child = os.fork()
        if child == 0:
            for wait in (line.next, lambda: plant.read(1)):
                try:
                    wait()
                except cokuyo.ClosedError as error:
                    print(error, flush=True)
            line.close()
            plant.close()
            with cokuyo.connect({plant.address!r}, token="t") as plant:
                print(plant.read(1).value.data, flush=True)
            os._exit(0)
        assert os.waitpid(child, 0)[1] == 0
        print(plant.read(1).value.data)
    """)
    done = run(plant, code)
    assert done.stderr == ""
    said = done.stdout.splitlines()
    assert ["connect again" in line for line in said] == [True, True, False, False]
    assert said[2:] == ["10", "10"]


def test_a_program_ends_while_it_follows(plant):
    code = textwrap.dedent("""
        import threading
        line = plant.follow_every(1)
        threading.Thread(target=lambda: list(line), daemon=True).start()
        plant.read(1)
        print("end")
    """)
    done = run(plant, code)
    assert (done.returncode, done.stdout, done.stderr) == (0, "end\n", "")
