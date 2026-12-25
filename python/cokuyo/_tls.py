"""Which servers are trusted."""

from __future__ import annotations

import hashlib
import re
import ssl

import truststore

from cokuyo._errors import InvalidError, UntrustedError

_DIGITS = re.compile(r"[0-9a-fA-F]{64}")

_LONG = 0x80
_VERSION = 0xA0


def fingerprint(text: str) -> bytes:
    """Read 64 hexadecimal digits, with colons or without them."""
    digits = text.replace(":", "")
    if not _DIGITS.fullmatch(digits):
        message = "a fingerprint has 64 hexadecimal digits"
        raise InvalidError(message)
    return bytes.fromhex(digits)


class Tls:
    """How a client speaks TLS, and with whom."""

    def __init__(self, authorities: bytes | None, key: str | None) -> None:
        self._key = None if key is None else fingerprint(key)
        self.context: ssl.SSLContext
        if self._key is not None:
            self.context = anyone()
        elif authorities is None:
            self.context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        else:
            self.context = _of_authorities(authorities)

    def check(self, certificate: bytes | None) -> None:
        """Refuse a server that has another key.

        As in SSH, the key alone says who it is. A machine without a battery may
        believe that any certificate has expired.
        """
        if self._key is None:
            return
        if certificate is None:
            message = "the server has no certificate"
            raise UntrustedError(message, "")
        if key_of(certificate) != self._key:
            raise untrusted(certificate)


def anyone() -> ssl.SSLContext:
    """Give a way to speak with any server, to ask for its key."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _of_authorities(pem: bytes) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # An authority is trusted also when another one signed it.
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    try:
        context.load_verify_locations(cadata=pem.decode("ascii"))
    except (ValueError, ssl.SSLError) as error:
        message = f"TLS: {error}"
        raise InvalidError(message) from error
    return context


def untrusted(certificate: bytes) -> UntrustedError:
    """Say which key a server has that is not trusted."""
    key = key_of(certificate).hex(":").upper()
    return UntrustedError(
        "the certificate of the server is not trusted; the fingerprint of its key is "
        f"{key}",
        key,
    )


def key_of(certificate: bytes) -> bytes:
    """Give the SHA-256 of the public key of a certificate, given in DER.

    It stays the same when the certificate is renewed.
    """
    start, _ = _inside(certificate, 0)
    at, _ = _inside(certificate, start)
    if certificate[at] == _VERSION:
        at = _inside(certificate, at)[1]
    # The serial number, the algorithm, who signed it, the dates and its name.
    for _ in range(5):
        at = _inside(certificate, at)[1]
    return hashlib.sha256(certificate[at : _inside(certificate, at)[1]]).digest()


def _inside(der: bytes, at: int) -> tuple[int, int]:
    """Give where the content of an element starts and ends."""
    size, at = der[at + 1], at + 2
    if size >= _LONG:
        start, at = at, at + size - _LONG
        size = int.from_bytes(der[start:at], "big")
    return at, at + size
