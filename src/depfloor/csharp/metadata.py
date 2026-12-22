"""Read which types and members a .NET assembly has. It is never loaded.

The format is described in ECMA-335, part II: section 22 lists the tables, and 24 their layout.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import islice, pairwise

# Which tables a coded index can point to. The position is what its lowest bits stand for.
CODED: dict[str, tuple[int, ...]] = {
    "TypeDefOrRef": (2, 1, 27),
    "HasConstant": (4, 8, 23),
    "HasCustomAttribute": (
        6, 4, 1, 2, 8, 9, 10, 0, 14, 23, 20, 17, 26, 27, 32, 35, 38, 39, 40, 42, 44, 43,
    ),
    "HasFieldMarshal": (4, 8),
    "HasDeclSecurity": (2, 6, 32),
    "MemberRefParent": (2, 1, 26, 6, 27),
    "HasSemantics": (20, 23),
    "MethodDefOrRef": (6, 10),
    "MemberForwarded": (4, 6),
    "Implementation": (38, 35, 39),
    "CustomAttributeType": (63, 63, 6, 10, 63),
    "ResolutionScope": (0, 26, 35, 1),
    "TypeOrMethodDef": (2, 6),
}  # fmt: skip
# The columns of each table: a number of bytes, S(trings), G(UID), B(lob), "#n" for an index
# into table n, or a coded index. Tables after the last one that is needed are left out.
TABLES: dict[int, str] = {
    0: "2 S G G G", 1: "ResolutionScope S S", 2: "4 S S TypeDefOrRef #4 #6", 3: "#4",
    4: "2 S B", 5: "#6", 6: "4 2 2 S B #8", 7: "#8", 8: "2 2 S", 9: "#2 TypeDefOrRef",
    10: "MemberRefParent S B", 11: "2 HasConstant B",
    12: "HasCustomAttribute CustomAttributeType B",
    13: "HasFieldMarshal B", 14: "2 HasDeclSecurity B", 15: "2 4 #2", 16: "4 #4", 17: "B",
    18: "#2 #20", 19: "#20", 20: "2 S TypeDefOrRef", 21: "#2 #23", 22: "#23", 23: "2 S B",
    24: "2 #6 HasSemantics", 25: "#2 MethodDefOrRef MethodDefOrRef", 26: "S", 27: "B",
    28: "2 MemberForwarded S #26", 29: "4 #4", 30: "4 4", 31: "4", 32: "4 2 2 2 2 4 B S S",
    33: "4", 34: "4 4 4", 35: "2 2 2 2 4 B S S B", 36: "4 #35", 37: "4 4 4 #35", 38: "4 S B",
    39: "4 4 S S Implementation", 40: "4 4 S Implementation", 41: "#2 #2",
}  # fmt: skip
TYPE_REF, TYPE_DEF, FIELD, METHOD, INTERFACE, TYPE_SPEC = 1, 2, 4, 6, 9, 27
EXPORTED, NESTED = 39, 41
MAX_NESTED = 50
MAX_TYPES = 100_000
MAX_ROWS = 2_000_000  # of one table
MAX_BASES = 1000
MAX_TEXT = 50_000_000  # characters of all names together
VISIBLE_MEMBER = {4, 5, 6}  # protected, protected internal, public
ACCESSORS = ("get_", "set_", "add_", "remove_")


@dataclass(slots=True)
class TypeInfo:
    """A type by its full name: ``Lib.Outer.Inner<>`` stands for ``Inner`1`` in ``Outer``."""

    name: str
    namespace: str
    visible: bool
    is_interface: bool = False
    bases: set[str] = field(default_factory=set)
    # Methods, fields, properties, events and types in it. "?" is for what is not public.
    static: set[str] = field(default_factory=set)
    instance: set[str] = field(default_factory=set)
    hidden: set[str] = field(default_factory=set)


@dataclass
class Assembly:
    types: list[TypeInfo] = field(default_factory=list)
    forwards: set[str] = field(default_factory=set)  # that are in another assembly now


def display(name: str) -> str:
    """``Name`2`` is written ``Name<,>``, as in ``typeof(Name<,>)``."""
    plain, tick, count = name.partition("`")
    if tick and count.isdecimal() and 0 < len(count) < 3 and int(count):
        return f"{plain}<{',' * (int(count) - 1)}>"
    return name


def read_assembly(data: bytes) -> Assembly | None:
    """None if this is not a .NET assembly. Raises ``ValueError`` if it cannot be read."""
    try:
        start = _find_metadata(data)
        return _Reader(data, start).read() if start is not None else None
    except (struct.error, IndexError, KeyError, OverflowError) as exc:
        raise ValueError(f"unreadable assembly: {exc!r}") from exc


def _find_metadata(data: bytes) -> int | None:
    if data[:2] != b"MZ":
        raise ValueError("not a DLL")
    header = struct.unpack_from("<I", data, 0x3C)[0]
    if data[header : header + 4] != b"PE\0\0":
        raise ValueError("not a DLL")
    sections, size = struct.unpack_from("<H12xH", data, header + 6)
    optional = header + 24
    magic = struct.unpack_from("<H", data, optional)[0]
    directories = optional + {0x10B: 96, 0x20B: 112}[magic]
    if struct.unpack_from("<I", data, directories - 4)[0] <= 14:
        return None
    runtime = struct.unpack_from("<I", data, directories + 14 * 8)[0]
    if not runtime:
        return None  # Native code.

    def position(address: int) -> int:
        for index in range(sections):
            entry = optional + size + index * 40
            length, start, raw_length, raw = struct.unpack_from("<IIII", data, entry + 8)
            if start <= address < start + max(length, raw_length):
                return int(raw + address - start)
        raise ValueError("an address is outside of the file")

    return position(struct.unpack_from("<I", data, position(runtime) + 8)[0])


class _Table:
    """The rows, which are only unpacked when needed: a list would take much more memory."""

    def __init__(self, data: memoryview, layout: struct.Struct) -> None:
        self.data = data
        self.layout = layout

    def __len__(self) -> int:
        return len(self.data) // self.layout.size

    def __getitem__(self, index: int) -> tuple[int, ...]:
        if not 0 <= index < len(self):
            raise IndexError("no such row")
        return self.layout.unpack_from(self.data, index * self.layout.size)

    def __iter__(self) -> Iterator[tuple[int, ...]]:
        return self.layout.iter_unpack(self.data)


class _Ranges:
    """The rows that belong to each type. They are in the same order as the types."""

    def __init__(self, table: _Table) -> None:
        self.rows = iter(table)
        self.position = 1

    def part(self, first: int, last: int | None) -> Iterator[tuple[int, ...]]:
        """From row ``first`` to before ``last``, both counted from 1."""
        for _ in islice(self.rows, max(first - self.position, 0)):
            self.position += 1
        count = None if last is None else max(last - self.position, 0)
        for row in islice(self.rows, count):
            self.position += 1
            yield row


class _Reader:
    def __init__(self, data: bytes, root: int) -> None:
        self.data = data
        if data[root : root + 4] != b"BSJB":
            raise ValueError("no metadata")
        position = root + 16 + struct.unpack_from("<I", data, root + 12)[0]
        count = struct.unpack_from("<H", data, position + 2)[0]
        position += 4
        streams: dict[bytes, int] = {}
        for _ in range(min(count, 32)):
            offset = struct.unpack_from("<I", data, position)[0]
            name = data[position + 8 : position + 40].partition(b"\0")[0]
            streams[name] = root + offset
            position += 8 + (len(name) // 4 + 1) * 4
        if b"#~" not in streams:
            raise ValueError("its tables are not in the usual form")
        self.strings = streams[b"#Strings"]
        self.blobs = streams.get(b"#Blob", 0)
        self._names: dict[int, str] = {}
        self._length = 0
        self._open_tables(streams[b"#~"])

    def _open_tables(self, position: int) -> None:
        heaps, valid = struct.unpack_from("<6xBxQ", self.data, position)
        position += 24
        self.rows: dict[int, int] = {}
        for table in range(64):
            if valid >> table & 1:
                self.rows[table] = struct.unpack_from("<I", self.data, position)[0]
                position += 4
        position += 4 if heaps & 0x40 else 0

        def width(column: str) -> int:
            if column.isdecimal():
                return int(column)
            if column in "SGB":
                return 4 if heaps & {"S": 1, "G": 2, "B": 4}[column] else 2
            if column[0] == "#":
                return 4 if self.rows.get(int(column[1:]), 0) >= 1 << 16 else 2
            targets = CODED[column]
            bits = (len(targets) - 1).bit_length()
            most = max(self.rows.get(table, 0) for table in targets)
            return 4 if most >= 1 << (16 - bits) else 2

        self.layout: dict[int, tuple[int, struct.Struct]] = {}
        for table, count in sorted(self.rows.items()):
            if table not in TABLES:
                break
            widths = [width(column) for column in TABLES[table].split()]
            layout = struct.Struct("<" + "".join({2: "H", 4: "I"}[w] for w in widths))
            self.layout[table] = position, layout
            position += layout.size * count
            if position > len(self.data):
                raise ValueError("a table is outside of the file")

    def table(self, number: int) -> _Table:
        if number not in self.layout:
            return _Table(memoryview(b""), struct.Struct("B"))
        if self.rows[number] > MAX_ROWS:
            raise ValueError("it has too many entries")
        start, layout = self.layout[number]
        end = start + layout.size * self.rows[number]
        return _Table(memoryview(self.data)[start:end], layout)

    def string(self, offset: int) -> str:
        if offset not in self._names:
            start = self.strings + offset
            end = self.data.index(b"\0", start, start + 4096)
            self._count(end - start)
            self._names[offset] = self.data[start:end].decode("utf-8", "replace")
        return self._names[offset]

    def _count(self, length: int) -> None:
        self._length += length
        if self._length > MAX_TEXT:
            raise ValueError("its names are too long")

    def _join(self, *names: str) -> str:
        self._count(sum(map(len, names)))
        return ".".join(filter(None, names))

    def read(self) -> Assembly:
        types, refs = self.table(TYPE_DEF), self.table(TYPE_REF)
        if len(types) > MAX_TYPES:
            raise ValueError("it has too many types")
        if any(b[4] < a[4] or b[5] < a[5] for a, b in pairwise(types)):
            raise ValueError("its types share members")
        outer = {inner - 1: owner - 1 for inner, owner in self.table(NESTED)}
        found: list[TypeInfo] = []

        def chain(index: int, above: Callable[[int], int | None]) -> Iterator[int]:
            for _ in range(MAX_NESTED):
                yield index
                following = above(index)
                if following is None:
                    return
                index = following
            raise ValueError("types are nested too deeply")

        def above_ref(index: int) -> int | None:
            scope = refs[index][0]
            return (scope >> 2) - 1 if scope & 3 == 3 and scope >> 2 else None

        for index, row in enumerate(types):
            around = list(chain(index, outer.get))
            namespace = self.string(types[around[-1]][2])
            names = [display(self.string(types[i][1])) for i in reversed(around)]
            levels = [types[i][0] & 7 for i in around]
            # 1: public; nested in others: 2 public, 4 protected, 7 protected internal
            visible = levels[-1] == 1 and all(level in (2, 4, 7) for level in levels[:-1])
            full = self._join(namespace, *names)
            found.append(TypeInfo(full, namespace, visible, bool(row[0] & 0x20)))

        def named(coded: int) -> str:
            """The full name of a base type; empty if it is a generic one."""
            kind, index = coded & 3, (coded >> 2) - 1
            if index < 0:
                return ""
            if kind == 0:
                return found[index].name
            if kind == 2:
                coded = self._generic(specs[index][0]) if index < len(specs) else 0
                return named(coded) if coded and coded & 3 != 2 else ""
            around = list(chain(index, above_ref))
            names = [display(self.string(refs[i][1])) for i in reversed(around)]
            return self._join(self.string(refs[around[-1]][2]), *names)

        specs = self.table(TYPE_SPEC)
        fields, methods = _Ranges(self.table(FIELD)), _Ranges(self.table(METHOD))
        for index, (item, row) in enumerate(zip(found, types, strict=True)):
            if row[3]:
                item.bases.add(named(row[3]))
            following = types[index + 1] if index + 1 < len(types) else None
            for flags, offset, _ in fields.part(row[4], following[4] if following else None):
                self._add(item, flags, self.string(offset))
            for method in methods.part(row[5], following[5] if following else None):
                name = self.string(method[3])
                self._add(item, method[2], name)
                if method[2] & 0x800 and name.startswith(ACCESSORS):
                    self._add(item, method[2], name.partition("_")[2])
            if index in outer:
                owner = found[outer[index]]
                simple = item.name[len(owner.name) + 1 :]
                (owner.static if row[0] & 7 in (2, 4, 7) else owner.hidden).add(simple)
        for index, coded in self.table(INTERFACE):
            if found[index - 1].is_interface:
                bases = found[index - 1].bases
                bases.add(named(coded))
                if len(bases) > MAX_BASES:
                    raise ValueError("a type has too many bases")
        forwards = {
            self._join(self.string(space), display(self.string(name)))
            for _, _, name, space, _ in self.table(EXPORTED)
        }
        return Assembly(found, forwards)

    def _generic(self, offset: int) -> int:
        """What ``Base`` in ``Base<X>`` refers to, from its signature."""
        start = self.blobs + offset
        length = self.data[start]
        if length & 0x80 or self.data[start + 1 : start + 2] != b"\x15":
            return 0
        # Element type, class or value type, then a compressed number.
        first, *rest = self.data[start + 3 : start + 7]
        if first < 0x80:
            return first
        if first < 0xC0:
            return (first & 0x3F) << 8 | rest[0]
        return (first & 0x1F) << 24 | rest[0] << 16 | rest[1] << 8 | rest[2]

    @staticmethod
    def _add(item: TypeInfo, flags: int, name: str) -> None:
        if flags & 7 not in VISIBLE_MEMBER:
            item.hidden.add(name)
        elif flags & 0x10:
            item.static.add(name)
        else:
            item.instance.add(name)
