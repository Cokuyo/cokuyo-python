"""The session of a program, and which servers it trusts."""

import ssl
import threading
import time

import pytest
import trustme
from aiohttp import web
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509 import load_pem_x509_certificate

import cokuyo
from cokuyo import _auth
from plant import error
from script import SOON, Script, later


def test_a_token_that_ends_is_changed_before_and_after(script):
    script.tokens_last = 3
    client = script.connect()
    script.tokens_last = 900
    following = later(client.follow, 7)
    line = script.enter()
    number, _ = line.asked("subscribe")
    line.open(number, [(7, 20)])
    number, asked = line.asked("refresh_session")
    assert asked.access_token == "access-2"
    line.reply(number, refresh_session={})

    line.goodbye("TOKEN_EXPIRED")
    line = script.enter()
    assert line.token == "access-3"
    line.goodbye("REVOKED")
    # Hello may be what finds it out.
    line = script.next_line()
    assert line.hello() == "access-4"
    line.goodbye("REFUSED", error("UNAUTHENTICATED", "it expired"))
    assert script.enter().token == "access-5"
    following.result(SOON)
    client.close()


def test_a_token_ends_also_while_the_machine_sleeps(script, monkeypatch):
    with script.connect() as client:
        clock = _auth.now
        monkeypatch.setattr(_auth, "now", lambda: clock() + 3600)
        later(client.read, 7)
        assert script.enter().token == "access-2"


def test_many_at_once_ask_for_the_next_session_only_once(script):
    script.tokens_last = -5
    with cokuyo.connect(script.address, email="a@b.c", password="secret") as client:
        script.tokens_last = 900
        script.login_takes = 0.2
        # Nobody asks at that address for the history, so it is another thing.
        asked = [later(client.history, 7, "2026-01-01") for _ in range(8)]
        for one in asked:
            with pytest.raises(cokuyo.NotUnderstoodError, match="404"):
                one.result(SOON)
    assert len(script.logins) == 2
    assert script.logins[1].refresh_token == "refresh-1"


def test_a_session_that_ended_ends_what_is_followed(script):
    with cokuyo.connect(script.address, email="a@b.c", password="secret") as client:
        following = later(client.follow, 7)
        line = script.enter()
        line.open(line.asked("subscribe")[0], [(7, 20)])
        following = following.result(SOON)
        assert following.next(SOON).value.data == 20
        script.refuse = error("UNAUTHENTICATED", "the session was revoked")
        line.goodbye("REVOKED")
        assert following.next(SOON).is_current is False
        for _ in range(2):
            with pytest.raises(cokuyo.SessionEndedError):
                following.next(SOON)
        with pytest.raises(cokuyo.SessionEndedError):
            client.write(7, 1)


def test_the_secrets_are_not_logged(script, caplog):
    caplog.set_level(0)
    with cokuyo.connect(script.address, email="a@b.c", password="secret") as client:
        later(client.read, 7)
        line = script.enter()
        line.asked("read_values")
        line.drop()
        script.enter()
    said = [one for one in caplog.records if one.name.startswith("cokuyo")]
    assert said
    for one in said:
        assert not {"secret", "access-1", "refresh-1"} & set(one.getMessage().split())


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (lambda: web.Response(text="<html>", content_type="text/html"), "text/html"),
        (lambda: web.Response(status=502, text="bad gateway"), "HTTP 502"),
        (
            lambda: web.Response(
                body=b"\xff\xff", content_type="application/x-protobuf"
            ),
            "is not a",
        ),
        (lambda: web.Response(content_type="application/x-protobuf"), "no session"),
    ],
)
def test_a_server_that_is_another_thing_is_not_understood(script, answer, expected):
    script.answer = answer
    with pytest.raises(cokuyo.NotUnderstoodError, match=expected):
        script.connect()


@pytest.fixture(scope="module")
def authority():
    """Give an authority that no system trusts."""
    return trustme.CA()


@pytest.fixture
def secure(authority):
    """Start a server with TLS, and give the fingerprint of its key too."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    certificate = authority.issue_cert("localhost")
    certificate.configure_cert(context)
    pem = certificate.cert_chain_pems[0].bytes()
    key = load_pem_x509_certificate(pem).public_key()
    digest = hashes.Hash(hashes.SHA256())
    digest.update(
        key.public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    with Script(context) as script:
        yield script, digest.finalize().hex(":").upper()


def test_a_server_that_nobody_knows_is_not_trusted(secure):
    script, key = secure
    with pytest.raises(cokuyo.UntrustedError) as info:
        script.connect()
    assert info.value.fingerprint == key
    with pytest.raises(cokuyo.UntrustedError) as info:
        script.connect(key="00" * 32)
    assert info.value.fingerprint == key
    assert script.logins == []


def test_a_server_is_trusted_by_its_key_or_by_its_authority(secure, authority):
    script, key = secure
    pem = authority.cert_pem.bytes()
    for trusted in ({"key": key}, {"authorities": pem}):
        with script.connect(**trusted) as client:
            read = later(client.read, 7)
            line = script.enter()
            line.open(line.asked("read_values")[0], [(7, 1)], what="read_values")
            assert read.result(SOON).value.data == 1


def test_the_name_of_the_server_is_looked_at(secure, authority):
    script, _ = secure
    pem = authority.cert_pem.bytes()
    address = script.address.replace("localhost", "127.0.0.1")
    with pytest.raises(cokuyo.UntrustedError):
        cokuyo.connect(address, token="token", authorities=pem)
    assert script.logins == []


def test_a_thread_waits_for_its_own_answer(script, person):
    reads = {id_: later(person.read, id_) for id_ in range(1, 9)}
    line = script.enter()
    asked = [line.asked("read_values") for _ in reads]
    for number, read in reversed(asked):
        id_ = read.ids[0]
        line.open(number, [(id_, id_ * 10)], what="read_values")
    for id_, read in reads.items():
        assert read.result(SOON).value.data == id_ * 10


def test_closing_twice_and_from_several_threads(script):
    client = script.connect()
    threads = [threading.Thread(target=client.close) for _ in range(8)]
    for thread in threads:
        thread.start()
    begun = time.monotonic()
    for thread in threads:
        thread.join(SOON)
    client.close()
    assert time.monotonic() - begun < 2
