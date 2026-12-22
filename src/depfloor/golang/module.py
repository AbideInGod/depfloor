"""Answer whether a version of a Go module has a package, or something in it."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from ..api import State
from ..pinned import Name
from .tokens import Tokens, tokenize

NOT_BUILT = re.compile(r"^//(?:go:build|\s*\+build) +ignore\b", re.MULTILINE)


@dataclass
class GoPackage:
    names: set[str] = field(default_factory=set)
    # The fields of structs; None if they come from another type.
    structs: dict[str, set[str] | None] = field(default_factory=dict)
    embedding: set[str] = field(default_factory=set)  # structs that have the fields of others
    called: Counter[str] = field(default_factory=Counter)  # what its files say it is called
    reliable: bool = True


class GoModule:
    def __init__(
        self,
        path: str,
        files: dict[str, bytes | None],
        is_module: Callable[[str], bool] = lambda path: False,
    ) -> None:
        """``files`` are those of the module, without the directory that has its name."""
        self.path = path
        self.is_module = is_module
        self.folders: dict[str, list[tuple[str, bytes | None]]] = {}
        for name, data in files.items():
            folder, _, short = name.rpartition("/")
            if short.endswith(".go") and not short.endswith("_test.go") and short[0] not in "_.":
                self.folders.setdefault(folder, []).append((short, data))
        self._packages: dict[str, GoPackage] = {}
        self.size = sum(len(data) for data in files.values() if data)

    def package(self, path: str) -> GoPackage | None:
        folder = path[len(self.path) :].strip("/")
        if folder not in self.folders:
            return None
        if folder not in self._packages:
            self._packages[folder] = read_package([data for _, data in self.folders[folder]])
        return self._packages[folder]

    def called(self, path: str) -> str | None:
        """The name of a package in the code, which can differ from the end of its path."""
        package = self.package(path)
        names = package.called.most_common(1) if package else []
        return names[0][0] if names else None

    def state(self, symbol: Name) -> State:
        if symbol.owner != self.path and not symbol.owner.startswith(self.path + "/"):
            return State.MISSING
        package = self.package(symbol.owner)
        if package is None:
            return State.UNKNOWN if self._has_moved(symbol.owner) else State.MISSING
        absent = State.MISSING if package.reliable else State.UNKNOWN
        if not symbol.member:
            return State.EXISTS
        if symbol.member not in package.names:
            return absent
        if not symbol.field:
            return State.EXISTS
        fields = package.structs.get(symbol.member)
        if fields is None:
            return State.UNKNOWN
        if symbol.field in fields:
            return State.EXISTS
        # Since Go 1.27, the fields of embedded structs can be set as if they were its own.
        return State.UNKNOWN if symbol.member in package.embedding else absent

    def _has_moved(self, path: str) -> bool:
        """Whether the package may be in a module of its own now, which `go mod tidy` adds."""
        while len(path) > len(self.path):
            if self.is_module(path):
                return True
            path = path.rpartition("/")[0]
        return False


def read_package(files: list[bytes | None]) -> GoPackage:
    found = GoPackage()
    for data in files:
        if data is None:
            found.reliable = False
            continue
        text = data.decode("utf-8", "replace").removeprefix("\ufeff")
        tokens = tokenize(text)
        found.reliable &= tokens.reliable
        for index in range(len(tokens.items)):
            if tokens.text(index) == "package":
                if not NOT_BUILT.search(text, 0, tokens.items[index].position):
                    found.called[tokens.text(index + 1)] += 1
                break
        _read_declarations(tokens, found)
    if len(found.called) > 1:
        del found.called["main"], found.called["documentation"]
    return found


def statements(tokens: Tokens, index: int, end: int) -> Iterator[int]:
    """Where each statement between ``index`` and ``end`` begins."""
    while index < end:
        if tokens.text(index) != ";":
            yield index
        while index < end and tokens.text(index) != ";":
            index = tokens.end(index) if tokens.text(index) in ("(", "[", "{") else index
            index += 1
        index += 1


def group(tokens: Tokens, index: int) -> Iterator[int]:
    """Where each part of ``const ( ... )`` begins; without brackets, there is one."""
    if tokens.text(index) == "(":
        yield from statements(tokens, index + 1, tokens.end(index))
    else:
        yield index


def _read_declarations(tokens: Tokens, found: GoPackage) -> None:
    for index in statements(tokens, 0, len(tokens.items)):
        word = tokens.text(index)
        if word == "func" and tokens.kind(index + 1) == "name":
            found.names.add(tokens.text(index + 1))
        elif word in ("var", "const"):
            for start in group(tokens, index + 1):
                found.names.update(_listed(tokens, start))
        elif word == "type":
            for start in group(tokens, index + 1):
                _read_type(tokens, start, found)


def _listed(tokens: Tokens, index: int) -> Iterator[str]:
    """The names in ``a, b int``."""
    while tokens.kind(index) == "name":
        yield tokens.text(index)
        if tokens.text(index + 1) != ",":
            break
        index += 2


def _is_embedded(tokens: Tokens, index: int) -> bool:
    """Whether a part of a struct is only a type, such as ``*Base`` or ``pkg.Base[int]``."""
    if tokens.text(index) == "*" or tokens.text(index + 1) == ".":
        return True
    after = index + 1
    if tokens.text(after) == "[":
        after = tokens.end(after) + 1
    return tokens.text(after) in (";", "}", "") or tokens.kind(after) == "string"


def _read_type(tokens: Tokens, index: int, found: GoPackage) -> None:
    name = tokens.text(index)
    found.names.add(name)
    index += 1
    if tokens.text(index) == "[" and tokens.kind(index + 1) == "name":
        index = tokens.end(index) + 1  # type parameters
    if tokens.text(index) != "struct" or tokens.text(index + 1) != "{":
        found.structs[name] = None
        return
    fields: set[str] = set()
    for start in statements(tokens, index + 2, tokens.end(index + 1)):
        if _is_embedded(tokens, start):
            found.embedding.add(name)
        start += tokens.text(start) == "*"
        if tokens.text(start + 1) == ".":  # An embedded type of another package.
            fields.add(tokens.text(start + 2))
        else:
            fields.update(_listed(tokens, start))
    # It can be declared in several files, for different systems.
    known = found.structs.get(name, set())
    found.structs[name] = None if known is None else known | fields
