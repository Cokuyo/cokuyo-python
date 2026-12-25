"""How Protocol Buffers sends each thing, for what `hatch_build.py` writes."""

from __future__ import annotations

from struct import Struct
from struct import error as StructError  # noqa: N812
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from typing_extensions import Self

_BYTE = 0x7F
_LONGEST = 63
_ALL = (1 << 64) - 1
_NEGATIVE = 1 << 63

double = Struct("<d").pack
fixed64 = Struct("<Q").pack
read_double = Struct("<d").unpack_from
read_fixed64 = Struct("<Q").unpack_from

_SHORT = tuple(bytes((number,)) for number in range(_BYTE + 1))


class DecodeError(ValueError):
    """What arrived is not the message that it should be."""


class Message:
    """A message. It is never shown, since it may have a password."""

    __slots__: ClassVar[tuple[str, ...]] = ()

    def __repr__(self) -> str:
        """Say only which one it is."""
        return f"<{type(self).__name__}>"

    def encode(self) -> bytes:
        """Give it as it is sent."""
        raise NotImplementedError

    @classmethod
    def read(cls, data: bytes, at: int, end: int) -> Self:
        """Read it from the middle of another one."""
        raise NotImplementedError

    @classmethod
    def decode(cls, data: bytes) -> Self:
        """Read a whole one."""
        try:
            return cls.read(data, 0, len(data))
        except (IndexError, ValueError, RecursionError, StructError) as error:
            message = f"it is not a {cls.__name__}: {error}"
            raise DecodeError(message) from error


def varint(number: int) -> bytes:
    """Give a number of any size. The small ones take less."""
    if 0 <= number <= _BYTE:
        return _SHORT[number]
    number &= _ALL
    sent = bytearray()
    while number > _BYTE:
        sent.append(number & _BYTE | 0x80)
        number >>= 7
    sent.append(number)
    return bytes(sent)


def more(data: bytes, at: int, first: int) -> tuple[int, int]:
    """Read the rest of a number, and say where it ends."""
    number, shift = first & _BYTE, 7
    while True:
        byte = data[at]
        at += 1
        number |= (byte & _BYTE) << shift
        if byte <= _BYTE:
            return number & _ALL, at
        shift += 7
        if shift > _LONGEST:
            message = "a number does not end"
            raise ValueError(message)


def signed(number: int) -> int:
    """Read a number that may be negative."""
    return number - (_NEGATIVE << 1) if number >= _NEGATIVE else number


def skip(data: bytes, at: int, tag: int) -> int:
    """Go past a field that this version does not know."""
    kind = tag & 7
    if kind == 1:
        return at + 8
    if kind == 5:  # noqa: PLR2004
        return at + 4
    if kind not in {0, 2} or tag <= _BYTE >> 4:
        message = "a field is of no known type"
        raise ValueError(message)
    number = data[at]
    at += 1
    if number > _BYTE:
        number, at = more(data, at, number)
    return at + number if kind else at
