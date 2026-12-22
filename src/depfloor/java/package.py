"""Answer whether a release of a Maven package has a class or a member.

``MISSING`` is only given if no class file has the name, and if no other package that is
needed has it, or a class above that is not in the package.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable

from ..api import State
from ..pinned import Name
from .classfile import ClassFile, read_class
from .kotlin import KotlinName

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
    **dict.fromkeys(
        (
            "java/lang/Throwable",
            "java/lang/Exception",
            "java/lang/RuntimeException",
            "java/lang/Error",
            "java/io/IOException",
            "java/lang/IllegalArgumentException",
            "java/lang/IllegalStateException",
            "java/lang/UnsupportedOperationException",
        ),
        OBJECT
        | {
            "getMessage",
            "getLocalizedMessage",
            "getCause",
            "initCause",
            "printStackTrace",
            "fillInStackTrace",
            "getStackTrace",
            "setStackTrace",
            "addSuppressed",
            "getSuppressed",
        },
    ),
}
# Java had some of these, and some packages bring them for other versions.
OF_JAVA = ("java.", "javax.", "jdk.", "sun.", "com.sun.", "org.w3c.", "org.xml.")
MAX_ABOVE = 200
NOT_PUBLIC = {"internal", "shaded", "shadow", "shade", "repackaged", "thirdparty", "META-INF"}
MAX_SPELLINGS = 20  # files that would be the same class in source code
MAX_SEARCHED = 2 * 1024 * 1024 * 1024  # bytes to look for names of Kotlin in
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
        self._folders: dict[str, list[bytes | None]] = {}
        self._in_kotlin: dict[str, bool] = {}
        self._searched = 0
        for path, data in files.items():
            name = _name(path)
            self._files.setdefault(name, []).append(data)
            self._names.setdefault(in_source(name), set()).add(name)
            self._folders.setdefault(name.rpartition("/")[0], []).append(data)

    @property
    def names(self) -> list[str]:
        return list(self._names)

    def state(self, symbol: Name) -> State:
        found = self._state(symbol)
        if not isinstance(symbol, KotlinName):
            return found
        if symbol.member and symbol.owner in self._names:
            if f"{symbol.owner}.{symbol.member}" not in self._names and (
                self._is_kotlin(symbol.owner)
            ):
                return State.UNKNOWN  # It can be in the companion object.
        elif found is State.MISSING and self._may_be_in_kotlin(symbol.owner):
            return State.UNKNOWN
        return found

    def public(self) -> list[Name]:
        """The classes and members that others can use, without what is for the package only."""
        found = []
        for name in self._names:
            if any(part in NOT_PUBLIC or part.isdigit() for part in name.split(".")):
                continue
            if self._class(name) is not State.EXISTS:
                continue
            found.append(Name(name))
            members = {
                member
                for file in self._names[name]
                for item in self._read(file) or ()
                for member, usable in item.members.items()
                if usable and "$" not in member and member != "<clinit>"
            }
            found += [Name(name, member) for member in sorted(members)]
        return found

    def types(self, symbol: Name) -> dict[str, bool] | None:
        """The types of a member, as in "(I)V", or None if some may be elsewhere."""
        found: dict[str, bool] = {}
        pending, seen = list(self._names.get(symbol.owner, ())), set[str]()
        while pending:
            current = pending.pop()
            if current in seen or not current:
                continue
            if current in KNOWN and symbol.member not in KNOWN[current]:
                continue
            seen.add(current)
            read = self._read(current) if current in self._files else None
            if read is None or len(seen) > MAX_ABOVE:
                return None
            for item in read:
                for kind, usable in item.types.get(symbol.member or "", {}).items():
                    found[kind] = usable or found.get(kind, False)
                if symbol.member != "<init>":  # Nobody inherits a constructor.
                    pending += [item.parent, *item.interfaces]
        return found

    def files_in(self, folder: str) -> list[tuple[str, bytes | None]]:
        """The names, without the folder, and the content of the class files there."""
        return [
            (name.rpartition("/")[2], data)
            for name, versions in self._files.items()
            if name.rpartition("/")[0] == folder
            for data in versions
        ]

    def files(self) -> list[tuple[str, bytes | None]]:
        return [(name, data) for name, versions in self._files.items() for data in versions]

    def _is_kotlin(self, name: str) -> bool:
        return any(
            data is None or b"Lkotlin/Metadata;" in data
            for file in self._names[name]
            for data in self._files[file]
        )

    def _may_be_in_kotlin(self, name: str) -> bool:
        """Whether a function, a property or another name for a type may be called so.

        Kotlin lists them in a class for each file, as texts of their own.
        """
        if name not in self._in_kotlin:
            self._in_kotlin[name] = self._find_in_kotlin(name)
        return self._in_kotlin[name]

    def _find_in_kotlin(self, name: str) -> bool:
        if name.startswith("kotlin."):
            return True  # Its own packages have some of them in other places.
        folder, _, last = name.rpartition(".")
        while folder and folder.replace(".", "/") not in self._folders:
            folder = folder.rpartition(".")[0]
        wanted = [
            b"\1" + struct.pack(">H", len(w)) + w for w in (last.encode(), b"get" + last.encode())
        ]
        for data in self._folders.get(folder.replace(".", "/"), []):
            self._searched += len(data or b"")
            if data is None or self._searched > MAX_SEARCHED or any(w in data for w in wanted):
                return True
        package = name
        while (package := package.rpartition(".")[0]) and package.rpartition(".")[2][:1].isupper():
            pass  # Up to the package that the class is in.
        return self.elsewhere(f"{package}.*")

    def own_types(self, symbol: Name) -> set[str]:
        """The types of a member in the class itself."""
        read = [self._read(f) or [] for f in self._names.get(symbol.owner, ()) if f in self._files]
        every = (item.types.get(symbol.member or "", {}) for items in read for item in items)
        return {kind for types in every for kind, usable in types.items() if usable}

    def deprecated(self, symbol: Name) -> str | None:
        """An empty note if it is, as class files do not say more."""
        path = f"{symbol.owner}.{symbol.member}" if symbol.member else symbol.owner
        files = self._names.get(path) or self._names.get(symbol.owner, set())
        read = [self._read(file) for file in files if file in self._files]
        items = [item for found in read for item in found or ()]
        if not items or None in read or self.state(symbol) is not State.EXISTS:
            return None
        if path not in self._names:
            every = self.types(symbol)  # also those of the classes above
            if every is None or {k for k, usable in every.items() if usable} != (
                self.own_types(symbol)
            ):
                return None
            return "" if all(i.deprecated.get(symbol.member or "") for i in items) else None
        return "" if all(item.is_deprecated for item in items) else None

    def _state(self, symbol: Name) -> State:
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
    """The classes, and ``a.b.*`` for each package."""
    names = {_name(path) for path in paths}
    packages = {f"{name.rpartition('/')[0]}.*" for name in names}
    return {in_source(name) for name in names | packages}
