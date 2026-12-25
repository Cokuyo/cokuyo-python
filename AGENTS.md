# cokuyo-python: instructions for agents

This repository holds the official Python SDK of Cokuyo, the package `cokuyo` on PyPI. It
is all Python, and shares only the protocol with the SDKs for other languages. It is open
source under the MIT license.

## Layout

```
python/cokuyo/       what programs use, with its types and its documentation
  _client.py         connect, Client, Driver and what they follow
  _values.py         values and news
  _history.py        the past values, and their download
  _events.py         what happened
  _alarms.py         the alarms that need attention
  _errors.py         the exceptions
                     how it works inside
  _engine.py         the thread where the SDK works, and waiting for it
  _core.py           what a client does
  _auth.py _rest.py _tls.py   the session, HTTP and which servers are trusted
  _live.py           the live connection: connecting again, and what is sent again
  _socket.py         one connection of it
  _publisher.py      what a driver publishes, numbered
  _feed.py           what is followed: _latest.py, _every.py and _alarm_list.py
  _wire.py           how Protocol Buffers sends each thing
  _protocol.py       the messages: `hatch_build.py` writes it at each build
hatch_build.py       writes the messages from proto/
tests/plant.py       a simulated server, which a test can cut
tests/script.py      a server that does only what a test tells it, step by step
proto/               the definitions of the protocol: a submodule
examples/            programs that connect to a real server
```

## Rules

- When the network fails, every SDK of Cokuyo does the same: connecting again, catching up
  and writing only once. A change of that here goes to `cokuyo-rust` and `cokuyo-js` too.
- What a dependency needs, everybody who installs the SDK needs: only what is all Python, or
  works without its compiled part, and as few as possible.
- Everything of the network happens in the thread of `Engine`, and only there. What a program
  calls goes through `Engine.wait` or `Engine.tell`, so that Ctrl+C ends every wait.
- That thread never waits for the program, and calls no code of it but the handlers of its
  logs.
- A process that was forked never uses what its parent had: `Engine.check` says so.
- A driver may give 10,000 values each second on a Raspberry Pi, so what happens for each
  value is measured before it is changed.
- No silent errors. What fails is an `Error` of the SDK, and not one of a dependency.
- Tokens and passwords are never logged or shown.
- Generated code is never committed.
- Every public item has a docstring. Other comments are few, for what is not obvious.
- Nothing here may depend on private Cokuyo code. Keep private details out of files, issues
  and pull requests: this repository is public.
- Write everything in English.

## Releasing

1. In a pull request, change the version in `python/cokuyo/_version.py`, and add it to
   `CHANGELOG.md`.
2. Once it is merged, push the tag `v<version>` on that commit of `main`.
   `.github/workflows/publish.yml` checks it, builds it, tests what was built and
   publishes it on PyPI.

A version that is published cannot be changed, and its number cannot be used again.

## Checking locally

```sh
git submodule update --init
python -m venv .venv && . .venv/bin/activate
pip install --upgrade pip && pip install --group test --group lint --editable .
pytest
ruff format --check && ruff check && mypy
```

Install it again after a change in `proto/` or in `hatch_build.py`.
