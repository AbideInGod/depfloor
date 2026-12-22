"""Answer whether a release of a Maven package has a class or a member.

``MISSING`` is only given if no class file has the name, and if no other package that is
needed has it, or a class above that is not in the package.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from ..api import State
from ..pinned import Name
from .classfile import ClassFile, read_class

VERSIONED = re.compile(r"META-INF/versions/\d+/")
OBJECT = {
    "getClass", "hashCode", "equals", "clone", "toString", "notify", "notifyAll", "wait",
    "finalize",
}  # fmt: skip
# Classes of Java itself that are often above others, and what they bring.
KNOWN = {
    "java/lang/Object": OBJECT,
    "java/lang/Record": OBJECT,
    "java/lang/Enum": OBJECT
    | {"name", "ordinal", "compareTo", "getDeclaringClass", "describeConstable", "valueOf"},
    "java/lang/annotation/Annotation": OBJECT | {"annotationType"},
    "java/io/Serializable": set(),
    "java/lang/Cloneable": set(),
    "java/lang/Comparable": {"compareTo"},
    "java/lang/AutoCloseable": {"close"},
    "java/io/Closeable": {"close"},
    "java/lang/Runnable": {"run"},
}
# Java had some of these, and some packages bring them for other versions.
OF_JAVA = ("java.", "javax.", "jdk.", "sun.", "com.sun.", "org.w3c.", "org.xml.")
MAX_ABOVE = 200
MAX_SPELLINGS = 20  # files that would be the same class in source code
PER_FILE = 500  # bytes that remembering a file takes, about


class JavaPackage:
    def __init__(
        self,
        files: dict[str, bytes | None],
        elsewhere: Callable[[str], bool] = lambda name: False,
    ) -> None:
        """``elsewhere`` tells whether another package may have a class instead."""
        self.elsewhere = elsewhere
        self.size = sum(len(path) + len(data or b"") + PER_FILE for path, data in files.items())
        self._files: dict[str, list[bytes | None]] = {}
        self._classes: dict[str, list[ClassFile] | None] = {}
        self._gone: dict[str, State] = {}
        self._names: dict[str, set[str]] = {}  # as in source code -> as in files
        for path, data in files.items():
            name = _name(path)
            self._files.setdefault(name, []).append(data)
            self._names.setdefault(in_source(name), set()).add(name)

    @property
    def names(self) -> list[str]:
        return list(self._names)

    def state(self, symbol: Name) -> State:
        found = self._class(symbol.owner)
        if found is not State.EXISTS or not symbol.member:
            return found
        nested = self._class(f"{symbol.owner}.{symbol.member}", ask=False)
        if nested is not State.MISSING:
            return nested
        return self._member(symbol.owner, symbol.member)

    def _class(self, name: str, ask: bool = True) -> State:
        files = self._names.get(name, set())
        if not files:
            if not ask:
                return State.MISSING
            if name not in self._gone:
                unsure = name.startswith(OF_JAVA) or self._may_inherit(name) or self.elsewhere(name)
                self._gone[name] = State.UNKNOWN if unsure else State.MISSING
            return self._gone[name]
        if len(files) > MAX_SPELLINGS:
            return State.UNKNOWN
        for file in files:
            # A class is only visible if those around it are.
            outer = [file[: m.start()] for m in re.finditer(r"(?<!/)\$", file)]
            for part in (*outer, file):
                read = self._read(part) if part in self._files else []
                if read is None or any(not item.is_visible for item in read):
                    return State.UNKNOWN
        return State.EXISTS

    def _may_inherit(self, name: str) -> bool:
        """Whether a class in another one can come from a parent of that one."""
        outer, _, inner = name.rpartition(".")
        while outer and outer not in self._names:
            outer, _, inner = outer.rpartition(".")
        return bool(outer) and self._member(outer, inner) is not State.MISSING

    def _member(self, owner: str, name: str) -> State:
        pending, seen = list(self._names[owner]), set[str]()
        certain = True
        while pending:
            current = pending.pop()
            if current in seen or not current:
                continue
            seen.add(current)
            if len(seen) > MAX_ABOVE:
                return State.UNKNOWN
            if current in KNOWN:
                if name in KNOWN[current]:
                    return State.EXISTS
                continue
            read = self._read(current) if current in self._files else None
            if read is None:
                certain = False
                continue
            for item in read:
                if item.members.get(name):
                    return State.EXISTS
                certain &= name not in item.members
                certain &= name not in item.inner and "$" not in name
                if len(item.interfaces) > MAX_ABOVE:
                    return State.UNKNOWN
                pending += [item.parent, *item.interfaces]
        return State.MISSING if certain else State.UNKNOWN

    def _read(self, file: str) -> list[ClassFile] | None:
        """The class for each version of Java, or None if one cannot be read."""
        if file not in self._classes:
            try:
                self._classes[file] = [read_class(data or b"") for data in self._files[file]]
            except ValueError:
                self._classes[file] = None
        return self._classes[file]


def in_source(name: str) -> str:
    """``a/b/C$D`` is written as ``a.b.C.D``."""
    return name.replace("/", ".").replace("$", ".")


def _name(path: str) -> str:
    return VERSIONED.sub("", path).removesuffix(".class")


def in_sources(paths: list[str]) -> set[str]:
    return {in_source(_name(path)) for path in paths}
