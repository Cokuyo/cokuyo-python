"""Writes `cokuyo/_protocol.py` from the definitions in `proto`, at each build.

It takes only what the definitions of Cokuyo use of Protocol Buffers, and only the
messages that the SDK needs. What it writes needs no other package, and is much faster
than the Python version of `protobuf`, the only one that some systems have.
"""

from __future__ import annotations

import re
from keyword import iskeyword
from pathlib import Path
from typing import Any, NamedTuple

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

DEFINITIONS = Path("proto/cokuyo/v1")
WRITTEN = Path("python/cokuyo/_protocol.py")

# These, and what they have inside, are written: how to send the first ones, and how to
# read the others.
SENT = [
    "ClientMessage",
    "ExportEventsRequest",
    "ExportHistoryRequest",
    "LoginDriverRequest",
    "LoginRequest",
    "LoginServiceRequest",
    "LogoutRequest",
    "ReadEventsRequest",
    "ReadHistoryRequest",
    "RefreshLoginRequest",
    "VerifyEventsRequest",
]
RECEIVED = [
    "Error",
    "LoginDriverResponse",
    "LoginResponse",
    "LoginServiceResponse",
    "LogoutResponse",
    "ReadEventsResponse",
    "ReadHistoryResponse",
    "RefreshLoginResponse",
    "ServerMessage",
    "VerifyEventsResponse",
]

# Fields of what the SDK does not do yet, which it reads as those of a newer server.
LEFT_OUT = {
    "browse",
    "describe_variables",
    "edit_namespace",
    "subscribe_tree",
    "trace",
    "tree_update",
}

VARINT, FIXED64, BYTES = 0, 1, 2

# The type in Python of each one of the protocol, its value when it is left out and
# how it is sent.
SCALARS = {
    "bool": ("bool", "False", VARINT),
    "uint32": ("int", "0", VARINT),
    "uint64": ("int", "0", VARINT),
    "int64": ("int", "0", VARINT),
    "sint64": ("int", "0", VARINT),
    "fixed64": ("int", "0", FIXED64),
    "double": ("float", "0.0", FIXED64),
    "string": ("str", '""', BYTES),
    "bytes": ("bytes", 'b""', BYTES),
}


class Field(NamedTuple):
    """A field of a message."""

    name: str
    type: str
    number: int
    is_repeated: bool
    has_presence: bool


class Call(NamedTuple):
    """A call of the request channel."""

    method: str
    path: str


class Definitions:
    """What the files of the protocol define."""

    def __init__(self) -> None:
        self.messages: dict[str, list[Field]] = {}
        self.enums: dict[str, list[tuple[str, int]]] = {}
        self.calls: dict[str, Call] = {}


_TOKENS = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:[^"\\]|\\.)*"|[\w.]+|[^\w\s]', re.DOTALL)


class Reader:
    """Reads one file of definitions."""

    def __init__(self, text: str, found: Definitions) -> None:
        tokens = _TOKENS.findall(text)
        self.tokens = [one for one in tokens if not one.startswith(("//", "/*"))]
        self.at = 0
        self.found = found

    def next(self) -> str:
        self.at += 1
        return self.tokens[self.at - 1]

    def expect(self, wanted: str) -> None:
        if (token := self.next()) != wanted:
            message = f"{token!r} is where {wanted!r} should be"
            raise ValueError(message)

    def skip_block(self) -> list[str]:
        """Skip what is between braces, and give it."""
        self.expect("{")
        start, depth = self.at, 1
        while depth:
            depth += {"{": 1, "}": -1}.get(self.next(), 0)
        return self.tokens[start : self.at - 1]

    def skip_statement(self) -> None:
        while self.next() != ";":
            pass

    def read(self) -> None:
        while self.at < len(self.tokens):
            match kind := self.next():
                case "syntax" | "package" | "import" | "option":
                    self.skip_statement()
                case "message":
                    self.read_message()
                case "enum":
                    self.read_enum()
                case "service":
                    self.next()
                    self.read_calls(self.skip_block())
                case _:
                    message = f"{kind!r} is not known"
                    raise ValueError(message)

    def read_message(self) -> None:
        name = self.next()
        fields: list[Field] = []
        self.expect("{")
        in_oneof = False
        while True:
            match token := self.next():
                case "}" if in_oneof:
                    in_oneof = False
                case "}":
                    break
                case "oneof":
                    self.next()
                    self.expect("{")
                    in_oneof = True
                case "reserved" | "option":
                    self.skip_statement()
                case _:
                    fields.append(self.read_field(token, in_oneof=in_oneof))
        self.found.messages[name] = fields

    def read_field(self, first: str, *, in_oneof: bool) -> Field:
        label = first if first in {"optional", "repeated"} else ""
        kind = self.next() if label else first
        if kind in {"message", "enum", "map", "group"}:
            message = f"{kind!r} inside a message is not known"
            raise ValueError(message)
        name = self.next()
        name = f"{name}_" if iskeyword(name) else name
        self.expect("=")
        number = int(self.next())
        self.skip_statement()
        has_presence = in_oneof or label == "optional"
        return Field(name, kind, number, label == "repeated", has_presence)

    def read_enum(self) -> None:
        name = self.next()
        values = []
        self.expect("{")
        while (value := self.next()) != "}":
            if value in {"reserved", "option"}:
                self.skip_statement()
                continue
            self.expect("=")
            values.append((value, int(self.next())))
            self.skip_statement()
        self.found.enums[name] = values

    def read_calls(self, tokens: list[str]) -> None:
        request = ""
        for at, token in enumerate(tokens):
            if token == "rpc":  # noqa: S105
                request = tokens[at + 3]
            elif token in {"get", "post", "put", "patch", "delete"}:
                path = tokens[at + 2].strip('"')
                self.found.calls[request] = Call(token.upper(), path)


class Writer:
    """Writes the module."""

    def __init__(self, found: Definitions) -> None:
        self.found = found
        self.lines: list[str] = []

    def write(self) -> str:
        sent, received = self.reached(SENT), self.reached(RECEIVED)
        self.lines = [
            '"""What the server and the SDK say to each other.',
            "",
            "`hatch_build.py` writes it from the definitions of the protocol, at each",
            "build: it is not edited by hand.",
            '"""',
            "",
            "# mypy: ignore-errors",
            "",
            "from __future__ import annotations",
            "",
            "from enum import IntEnum",
            "from typing import ClassVar",
            "",
            "from cokuyo._wire import Message, more, signed, skip, varint",
            "from cokuyo._wire import double, fixed64, read_double, read_fixed64",
        ]
        for name in sorted(sent | received):
            if name in self.found.enums:
                self.write_enum(name)
        for name in sorted(sent | received):
            if name in self.found.messages:
                self.write_message(name)
                if name in sent:
                    self.write_encode(self.fields(name))
                if name in received:
                    self.write_read(name, self.fields(name))
        return "\n".join(self.lines) + "\n"

    def reached(self, messages: list[str]) -> set[str]:
        """Give some messages, and what they have inside."""
        reached: set[str] = set()
        pending = list(messages)
        while pending:
            name = pending.pop()
            if name in reached or name in SCALARS:
                continue
            reached.add(name)
            if name in self.found.messages:
                pending += [one.type for one in self.fields(name)]
        return reached

    def fields(self, message: str) -> list[Field]:
        fields = self.found.messages[message]
        fields = [one for one in fields if one.name not in LEFT_OUT]
        return sorted(fields, key=lambda one: one.number)

    def write_enum(self, name: str) -> None:
        self.lines += ["", "", f"class {name}(IntEnum):"]
        self.lines += [f"    {value} = {n}" for value, n in self.found.enums[name]]

    def write_message(self, name: str) -> None:
        fields = self.fields(name)
        names = "".join(f'"{one.name}", ' for one in fields).rstrip()
        self.lines += ["", "", f"class {name}(Message):", f"    __slots__ = ({names})"]
        if call := self.found.calls.get(name):
            self.lines += [
                f'    METHOD: ClassVar[str] = "{call.method}"',
                f'    PATH: ClassVar[str] = "{call.path}"',
            ]
            if call.method == "GET":
                self.write_query(fields)
        if fields:
            self.lines += ["", "    def __init__(", "        self,", "        *,"]
            for one in fields:
                default = self.default(one)
                shown = f"{self.annotation(one)} = {default}"
                self.lines.append(f"        {one.name}: {shown},")
            self.lines.append("    ) -> None:")
            for one in fields:
                value = f"{one.name} or []" if one.is_repeated else one.name
                self.lines.append(f"        self.{one.name} = {value}")

    def write_query(self, fields: list[Field]) -> None:
        kind = "tuple[tuple[str, type[IntEnum] | None, bool], ...]"
        self.lines.append(f"    QUERY: ClassVar[{kind}] = (")
        for one in fields:
            if one.type in self.found.messages:
                message = f"{one.name} has no place in a query"
                raise ValueError(message)
            enum = one.type if one.type in self.found.enums else None
            sent = (one.name.removesuffix("_"), one.has_presence)
            self.lines.append(f'        ("{sent[0]}", {enum}, {sent[1]}),')
        self.lines.append("    )")

    def python_type(self, one: Field) -> str:
        if one.type in SCALARS:
            return SCALARS[one.type][0]
        return "int" if one.type in self.found.enums else one.type

    def annotation(self, one: Field) -> str:
        kind = self.python_type(one)
        if one.is_repeated:
            return f"list[{kind}] | None"
        if one.has_presence or one.type in self.found.messages:
            return f"{kind} | None"
        return kind

    def default(self, one: Field) -> str:
        if one.is_repeated or one.has_presence or one.type in self.found.messages:
            return "None"
        return SCALARS[one.type][1] if one.type in SCALARS else "0"

    def empty(self, one: Field) -> str:
        if one.is_repeated:
            return f"_{one.name}: list[{self.python_type(one)}] = []"
        return f"_{one.name} = {self.default(one)}"

    def wire_type(self, one: Field) -> int:
        if one.type in SCALARS:
            return SCALARS[one.type][2]
        return BYTES if one.type in self.found.messages else VARINT

    def write_encode(self, fields: list[Field]) -> None:
        self.lines += ["", "    def encode(self) -> bytes:"]
        if not fields:
            self.lines.append('        return b""')
            return
        self.lines.append("        parts: list[bytes] = []")
        for one in fields:
            is_packed = one.is_repeated and self.wire_type(one) != BYTES
            tag = key(one.number, BYTES if is_packed else self.wire_type(one))
            here = f"self.{one.name}"
            if is_packed:
                self.lines += [
                    f"        if {here}:",
                    f"            sent = [{self.sent(one)} for value in {here}]",
                    '            data = b"".join(sent)',
                    f"            parts += ({tag}, varint(len(data)), data)",
                ]
                continue
            if one.is_repeated:
                self.lines.append(f"        for value in {here}:")
            elif one.has_presence or one.type in self.found.messages:
                self.lines.append(f"        if (value := {here}) is not None:")
            else:
                self.lines.append(f"        if value := {here}:")
            if self.wire_type(one) == BYTES:
                self.lines += [
                    f"            data = {self.sent(one)}",
                    f"            parts += ({tag}, varint(len(data)), data)",
                ]
            else:
                self.lines.append(f"            parts += ({tag}, {self.sent(one)})")
        self.lines.append('        return b"".join(parts)')

    def sent(self, one: Field) -> str:
        """Give how `value` is sent."""
        if one.type in self.found.messages:
            return "value.encode()"
        return {
            "string": "value.encode()",
            "bytes": "value",
            "double": "double(value)",
            "fixed64": "fixed64(value)",
            "sint64": "varint(value << 1 ^ value >> 63)",
        }.get(one.type, "varint(value)")

    def write_read(self, name: str, fields: list[Field]) -> None:
        self.lines += [
            "",
            "    @classmethod",
            f"    def read(cls, data: bytes, at: int, end: int) -> {name}:",
            *(f"        {self.empty(one)}" for one in fields),
            "        while at < end:",
            "            tag = data[at]",
            "            at += 1",
            "            if tag > 0x7F:",
            "                tag, at = more(data, at, tag)",
        ]
        choice = "if"
        for one in fields:
            for is_packed in (False, True):
                if is_packed and (not one.is_repeated or self.wire_type(one) == BYTES):
                    continue
                wire_type = BYTES if is_packed else self.wire_type(one)
                tag = one.number << 3 | wire_type
                self.lines.append(f"            {choice} tag == {tag}:")
                choice = "elif"
                self.write_reading(one, is_packed=is_packed)
        if fields:
            self.lines.append("            else:")
            self.lines.append("                at = skip(data, at, tag)")
        else:
            self.lines.append("            at = skip(data, at, tag)")
        self.lines += [
            "        if at != end:",
            '            raise ValueError("it is cut")',
            # It is faster than calling the class.
            "        message = cls.__new__(cls)",
            *(f"        message.{one.name} = _{one.name}" for one in fields),
            "        return message",
        ]

    def write_reading(self, one: Field, *, is_packed: bool) -> None:
        there = f"_{one.name}"
        margin = " " * 16
        wire_type = self.wire_type(one)
        size = [
            "number = data[at]",
            "at += 1",
            "if number > 0x7F:",
            "    number, at = more(data, at, number)",
        ]
        store = f"{there}.append({{}})" if one.is_repeated else f"{there} = {{}}"
        if wire_type == BYTES:
            inside = {
                "string": "data[at:last].decode()",
                "bytes": "data[at:last]",
            }.get(one.type, f"{one.type}.read(data, at, last)")
            lines = [*size, "last = at + number", store.format(inside), "at = last"]
        elif wire_type == FIXED64:
            read = "read_double" if one.type == "double" else "read_fixed64"
            lines = [store.format(f"{read}(data, at)[0]"), "at += 8"]
        else:
            read = {
                "bool": "number != 0",
                "uint32": "number & 0xFFFFFFFF",
                "uint64": "number",
                "sint64": "number >> 1 ^ -(number & 1)",
            }.get(one.type, "signed(number)")
            lines = [*size, store.format(read)]
        if is_packed:
            head = [*size, "last = at + number", "while at < last:"]
            lines = [*head, *(f"    {line}" for line in lines)]
        self.lines += [margin + line for line in lines]


def key(number: int, wire_type: int) -> str:
    """Give what goes before a field, as it is written in Python."""
    left, sent = number << 3 | wire_type, bytearray()
    while left >> 7:
        sent.append(left & 0x7F | 0x80)
        left >>= 7
    sent.append(left)
    return repr(bytes(sent))


def generate(root: Path) -> None:
    """Write the module of the repository, or of the package of its sources."""
    files = sorted((root / DEFINITIONS).glob("*.proto"))
    if not files:
        message = (
            "the definitions of the protocol are not here: git submodule update --init"
        )
        raise FileNotFoundError(message)
    found = Definitions()
    for file in files:
        Reader(file.read_text(encoding="utf-8"), found).read()
    (root / WRITTEN).write_text(Writer(found).write(), encoding="utf-8")


class Hook(BuildHookInterface[Any]):
    """What hatchling calls before each build."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Write the module, also when the package is only linked."""
        del version, build_data
        generate(Path(self.root))
