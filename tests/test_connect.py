"""Logging in, trusting a server and processes."""

import os
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor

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
        others = [plant.follow_every(1), cokuyo.connect({plant.address!r}, token="t")]
        child = os.fork()
        if child == 0:
            for wait in (line.next, lambda: plant.read(1)):
                try:
                    wait()
                except cokuyo.ClosedError as error:
                    print(error, flush=True)
            line.close()
            plant.close()
            others.clear()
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
        import atexit
        import threading

        def follow():
            for news in line:
                pass

        atexit.register(lambda: print(plant.read(1).name))
        line = plant.follow_every(1)
        for _ in range(8):
            threading.Thread(target=follow, daemon=True).start()
        print("end")
    """)
    with ThreadPoolExecutor(4) as programs:
        ended = [programs.submit(run, plant, code) for _ in range(12)]
        while not all(one.done() for one in ended):
            plant.set(1, 11)
    for one in ended:
        done = one.result()
        assert (done.returncode, done.stderr) == (0, "")
        assert done.stdout == "end\n1\n"
