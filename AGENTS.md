# cokuyo-python: instructions for agents

This repository holds the official Python SDK of Cokuyo, the package `cokuyo` on PyPI. It
is a layer on the Rust SDK, the crate `cokuyo` on crates.io. It is open source under the
MIT license.

## Layout

```
python/cokuyo/       what programs use, with its types and its documentation
  _client.py         connect, Client, Driver and what they follow
  _values.py         values and news
  _history.py        the past values, and their download
  _alarms.py         the alarms that need attention
  _errors.py         the exceptions
src/                 cokuyo._native, the private part in Rust
  runtime.rs         waiting from Python for what the Rust SDK does
  ending.rs          what waits when Python ends
  convert.rs         values and news, from Rust to the classes of _values.py
  events.rs alarms.rs   what happened and the alarms, to the classes of theirs
  errors.rs          errors, from Rust to the classes of _errors.py
  logs.rs            the logs of the Rust SDK, to the logging of Python
tests/plant.py       a simulated server, which a test can cut
proto/               the definitions of the protocol: a submodule, only for that server
examples/            programs that connect to a real server
```

## Rules

- How to connect again, catch up and write only once is decided in `cokuyo-rust`. A change
  there comes here with a new version of the crate, and is never written here again.
- `cokuyo._native` is private and has no types of its own: whatever a program sees is
  declared in `python/cokuyo`, once.
- Nothing waits with Python locked, and Ctrl+C ends every wait: use `Engine::wait`.
- A thread of the Rust SDK never waits for Python.
- A thread goes back to Python only through `Back`, and a process that was forked never
  drops what its parent had: use `Engine::drop`. Otherwise the process crashes.
- No `unwrap`, `expect` or `panic!`, and no silent errors.
- Tokens and passwords are never logged or shown.
- Generated code is never committed.
- Every public item has a docstring. Other comments are few, for what is not obvious.
- Nothing here may depend on private Cokuyo code. Keep private details out of files, issues
  and pull requests: this repository is public.
- Write everything in English.

## Releasing

1. In a pull request, change the version in `Cargo.toml` and `Cargo.lock`, and add it to
   `CHANGELOG.md`.
2. Once it is merged, push the tag `v<version>` on that commit of `main`.
   `.github/workflows/publish.yml` checks it, builds it for each system, tests it and
   publishes it on PyPI.

A version that is published cannot be changed, and its number cannot be used again.

## Checking locally

```sh
git submodule update --init
python -m venv .venv && . .venv/bin/activate
pip install --upgrade pip && pip install maturin --group test --group lint
maturin develop
pytest
ruff format --check && ruff check && mypy
cargo fmt --check && cargo clippy --all-targets --locked -- -D warnings
cargo deny check
```
