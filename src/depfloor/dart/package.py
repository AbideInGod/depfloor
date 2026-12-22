"""Model the libraries of a Dart package by reading its source, never running it."""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from ..api import State
from .pubspec import Hosted, Node, PubspecError, dependency, read_pubspec
from .sdk import provides
from .source import Declaration, Directive, Unit, passes, read_unit

MAX_DEPTH = 3  # packages that pass on names of other packages
MAX_STEPS = 20_000  # files to look at for one name
MAX_ALL_STEPS = 5_000_000  # for all names
# These have members that callers can see, and nothing else adds any.
TYPES = {"class", "mixin", "enum", "extension"}

# The newest and the oldest release that a constraint allows, or nothing if that is unclear.
Resolver = Callable[[str, str], "list[DartPackage]"]


@dataclass(frozen=True)
class DartSymbol:
    """A library, a name that it provides, or a member or named parameter of that."""

    package: str
    library: str  # its path in lib
    name: str = ""
    member: str = ""
    keyword: str = ""

    @property
    def path(self) -> tuple[str, ...]:
        return tuple(p for p in (self.package, self.library, self.name, self.member) if p)

    def __str__(self) -> str:
        library = f"package:{self.package}/{self.library}"
        if not self.name:
            return library
        name = f"{self.name}.{self.member}" if self.member else self.name
        if self.keyword:
            name = f"{name}({self.keyword}:)"
        return f"{name} of {library}"


@dataclass
class Answer:
    state: State
    # If they are known; several if it depends on the release of another package.
    declarations: tuple[Declaration, ...] = ()


MISSING, UNKNOWN = Answer(State.MISSING), Answer(State.UNKNOWN)


def resolve_uri(uri: str | None, path: str, package: str) -> tuple[str, str] | None:
    """The package and the path in it that a file at ``path`` means; ``dart`` is a package, too."""
    if uri is None:
        return None
    scheme, colon, rest = uri.partition(":")
    if colon and scheme == "dart":
        return "dart:", rest
    if colon and scheme == "package":
        name, slash, inner = rest.partition("/")
        inner = posixpath.normpath(inner)
        return (name, f"lib/{inner}") if slash and not inner.startswith(("..", "/")) else None
    if colon or uri.startswith("/") or not uri:
        return None
    found = posixpath.normpath(posixpath.join(posixpath.dirname(path), uri))
    return None if found.startswith("..") else (package, found)


def _inside(found: Declaration, symbol: DartSymbol) -> State:
    """Whether it has the member or parameter of ``symbol``."""
    if symbol.member:
        if found.kind not in TYPES:
            return State.UNKNOWN
        member = found.members.get(symbol.member)
        if member is None:
            return State.MISSING if found.closed else State.UNKNOWN
        if member.kind == "instance":
            return State.UNKNOWN  # It is not what the code means.
        named = member.named
    elif found.kind in ("class", "extension"):
        named = found.members["new"].named if "new" in found.members else None
    else:
        named = found.named
    if not symbol.keyword:
        return State.EXISTS
    if named is None:
        return State.UNKNOWN
    return State.EXISTS if symbol.keyword in named else State.MISSING


class DartPackage:
    def __init__(
        self,
        name: str,
        files: dict[str, bytes | None],
        resolver: Resolver = lambda name, constraint: [],
    ) -> None:
        self.name = name
        self.files = {p: d for p, d in files.items() if p.startswith("lib/")}
        self.size = sum(len(d) for d in self.files.values() if d)
        self.resolver = resolver
        self.dependencies: dict[str, Node] = {}
        try:
            pubspec = read_pubspec((files.get("pubspec.yaml") or b"").decode("utf-8", "replace"))
            self.dependencies = pubspec.get("dependencies", Node()).mapping or {}
        except PubspecError:
            pass
        self.steps = 0
        self._units: dict[str, Unit | None] = {}
        self._answers: dict[tuple[str, str], Answer] = {}

    def unit(self, path: str) -> Unit | None:
        """None if the file is not there, or too large."""
        if path not in self._units:
            data = self.files.get(path)
            unit = None if data is None else read_unit(data.decode("utf-8", "replace"))
            self._units[path] = unit
        return self._units[path]

    def state(self, symbol: DartSymbol) -> State:
        if symbol.package != self.name:
            return State.UNKNOWN
        path = f"lib/{symbol.library}"
        if path not in self.files:
            return State.MISSING
        if not symbol.name:
            return State.EXISTS
        answer = self.lookup(path, symbol.name)
        if answer.state is not State.EXISTS or not (symbol.member or symbol.keyword):
            return answer.state
        states = [_inside(found, symbol) for found in answer.declarations]
        if states and (states[0] is State.EXISTS or len(set(states)) == 1):
            return states[0]
        return State.UNKNOWN

    def kind(self, symbol: DartSymbol) -> str:
        """What the name of ``symbol`` is, or an empty string if that is not known."""
        path = f"lib/{symbol.library}"
        found = self.lookup(path, symbol.name).declarations if path in self.files else ()
        return found[0].kind if found else ""

    def lookup(self, path: str, name: str, depth: int = 0) -> Answer:
        """The public name ``name`` of the library at ``path``."""
        key = path, name
        if key not in self._answers:
            self._answers[key] = _Search(self, name, depth).library(path, set())
        return self._answers[key]

    def exported(self, path: str) -> Iterator[str]:
        """Every name in the files of this package that the library could provide."""
        waiting, seen = [path], {path}
        while waiting:
            origin = waiting.pop()
            unit = self.unit(origin)
            if unit is None:
                continue
            yield from (n for n in unit.names if not n.startswith("_"))
            exports = [u for d in unit.directives if d.kind == "export" for u in d.uris]
            for uri in (*exports, *unit.parts):
                target = resolve_uri(uri, origin, self.name)
                if target and target[0] == self.name and target[1] not in seen:
                    seen.add(target[1])
                    waiting.append(target[1])


class _Search:
    def __init__(self, package: DartPackage, name: str, depth: int) -> None:
        self.package = package
        self.name = name
        self.depth = depth
        self.steps = 0

    def library(self, path: str, seen: set[str]) -> Answer:
        """``seen`` are files that were looked at, or are being looked at."""
        unclear = False
        waiting = [path]
        exports: list[tuple[Directive, str]] = []
        while waiting:
            path = waiting.pop()
            if path in seen:
                continue
            seen.add(path)
            self.steps += 1
            self.package.steps += 1
            unit = self.package.unit(path)
            if unit is None or self.steps > MAX_STEPS or self.package.steps > MAX_ALL_STEPS:
                unclear = True
                continue
            if self.name in unit.names:
                return Answer(State.EXISTS, (unit.names[self.name],))
            unclear |= not unit.clear
            exports += [(d, path) for d in unit.directives if d.kind == "export"]
            for uri in unit.parts:
                target = resolve_uri(uri, path, self.package.name)
                if target is None or target[0] != self.package.name:
                    unclear = True
                else:
                    waiting.append(target[1])
        for export, origin in exports:
            if not passes(self.name, export.combinators):
                continue
            answer = self._export(export, origin, seen)
            if answer.state is State.EXISTS:
                return answer
            unclear |= answer.state is State.UNKNOWN
        return UNKNOWN if unclear else MISSING

    def _export(self, export: Directive, origin: str, seen: set[str]) -> Answer:
        targets = [resolve_uri(u, origin, self.package.name) for u in export.uris]
        if len(targets) == 1:
            return self._target(targets[0], export, seen)
        # Which one it is depends on the platform.
        answers = [self._target(target, export, set(seen)) for target in targets]
        states = {a.state for a in answers}
        return Answer(states.pop()) if len(states) == 1 else UNKNOWN

    def _target(self, target: tuple[str, str] | None, export: Directive, seen: set[str]) -> Answer:
        if self.steps > MAX_STEPS or target is None:
            return UNKNOWN
        package, path = target
        if package == self.package.name:
            return self.library(path, seen)
        # The author says that it is there.
        named = any(c.shows and self.name in c.names for c in export.combinators)
        if package == "dart:":
            known = provides(path, self.name)
            if named or known:
                return Answer(State.EXISTS)
            return UNKNOWN if known is None else MISSING
        answer = self._elsewhere(package, path)
        return Answer(State.EXISTS) if named and answer.state is not State.EXISTS else answer

    def _elsewhere(self, package: str, path: str) -> Answer:
        node = self.package.dependencies.get(package)
        hosted = dependency(package, node) if node else ""
        if self.depth >= MAX_DEPTH or not isinstance(hosted, Hosted):
            return UNKNOWN
        found = self.package.resolver(package, hosted.constraint)
        if not found:
            return UNKNOWN
        answers = [
            p.lookup(path, self.name, self.depth + 1) if path in p.files else UNKNOWN for p in found
        ]
        # The first is the newest, which people usually have.
        if answers[0].state is State.EXISTS:
            if all(a.state is State.EXISTS and a.declarations for a in answers):
                return Answer(State.EXISTS, tuple(d for a in answers for d in a.declarations))
            return Answer(State.EXISTS)
        return MISSING if all(a.state is State.MISSING for a in answers) else UNKNOWN
