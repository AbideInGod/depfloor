"""Read the names in compiled classes."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

PUBLIC, PRIVATE, PROTECTED, SYNTHETIC = 0x0001, 0x0002, 0x0004, 0x1000
# How long the entries of the constant pool are, without the tag.
SIZES = {3: 4, 4: 4, 5: 8, 6: 8, 7: 2, 8: 2, 9: 4, 10: 4, 11: 4, 12: 4, 15: 3, 16: 2, 17: 4, 18: 4,
         19: 2, 20: 2}  # fmt: skip


@dataclass
class ClassFile:
    name: str  # with "/" and "$", as in the file
    is_visible: bool
    parent: str
    interfaces: list[str]
    members: dict[str, bool] = field(default_factory=dict)  # whether others can use them
    inner: set[str] = field(default_factory=set)  # nested classes, without what is around them
    # The types of each member that is not private, as in "(I)V", and whether others can use it.
    types: dict[str, dict[str, bool]] = field(default_factory=dict)
    is_deprecated: bool = False
    deprecated: dict[str, bool] = field(default_factory=dict)  # whether all of that name are


def read_class(data: bytes) -> ClassFile:
    """Raises ``ValueError`` if the file is damaged."""
    try:
        return _read(data)
    except (struct.error, IndexError, KeyError, TypeError) as exc:
        raise ValueError(f"damaged class file: {exc!r}") from exc


def _read(data: bytes) -> ClassFile:
    magic, _, _, count = struct.unpack_from(">IHHH", data)
    if magic != 0xCAFEBABE:
        raise ValueError("not a class file")
    pool: list[bytes | int | None] = [None] * max(count, 1)
    position, index = 10, 1
    while index < count:
        tag = data[position]
        if tag == 1:
            length = int.from_bytes(data[position + 1 : position + 3])
            pool[index] = data[position + 3 : position + 3 + length]
            position += 3 + length
        else:
            if tag == 7:
                pool[index] = int.from_bytes(data[position + 1 : position + 3])
            position += 1 + SIZES[tag]
            index += tag in (5, 6)  # They take two places.
        index += 1

    decoded: dict[int, str] = {}  # as many places can name the same long text

    def text(at: int) -> str:
        if at not in decoded:
            found = pool[at]
            if not isinstance(found, bytes):
                raise ValueError("damaged class file")
            decoded[at] = found.decode("utf-8", "replace")
        return decoded[at]

    def class_name(at: int) -> str:
        found = pool[at] if at else b""
        return text(found) if isinstance(found, int) else ""

    flags, this, above, interfaces = struct.unpack_from(">HHHH", data, position)
    position += 8
    result = ClassFile(
        class_name(this),
        bool(flags & PUBLIC),
        class_name(above),
        list(
            dict.fromkeys(
                class_name(i) for i in struct.unpack_from(f">{interfaces}H", data, position)
            )
        ),
    )
    position += 2 * interfaces
    for _ in range(2):  # Fields, then methods.
        (members,) = struct.unpack_from(">H", data, position)
        position += 2
        for _ in range(members):
            access, name, kind, attributes = struct.unpack_from(">HHHH", data, position)
            position += 8
            is_deprecated = False
            for _ in range(attributes):
                about, length = struct.unpack_from(">HI", data, position)
                is_deprecated |= pool[about] == b"Deprecated"
                position += 6 + length
            if not access & PRIVATE:
                usable = bool(access & (PUBLIC | PROTECTED)) and not access & SYNTHETIC
                word = text(name)
                result.members[word] = usable or result.members.get(word, False)
                result.types.setdefault(word, {})[text(kind)] = usable
                if usable:
                    known = result.deprecated.get(word, True)
                    result.deprecated[word] = known and is_deprecated
    (attributes,) = struct.unpack_from(">H", data, position)
    position += 2
    inside: dict[str, bool] | None = None
    for _ in range(attributes):
        name, length = struct.unpack_from(">HI", data, position)
        result.is_deprecated |= text(name) == "Deprecated"
        if text(name) == "InnerClasses":
            (classes,) = struct.unpack_from(">H", data, position + 6)
            if length != 2 + 8 * classes or inside is not None:
                raise ValueError("damaged class file")
            inside = {}
            for number in range(classes):
                inner, _, word, access = struct.unpack_from(
                    ">HHHH", data, position + 8 + 8 * number
                )
                usable = bool(word and access & (PUBLIC | PROTECTED) and not access & SYNTHETIC)
                inside[class_name(inner)] = usable
        position += 6 + length
    if position > len(data):
        raise ValueError("damaged class file")
    inside = inside or {}
    result.is_visible = inside.pop(result.name, result.is_visible)
    result.inner = {inner.rpartition("$")[2] for inner in inside}
    return result
