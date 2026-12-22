"""Compare what a C# project uses with the newest version of each package."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..api import State
from ..check import Result
from ..pinned import Name, PinnedReleases
from ..pinned import check as check_pinned
from ..upgrade import Upgrade
from ..usage import Usage
from .package import NugetPackage
from .project import CsharpProject
from .registry import NugetRegistry
from .usage import Found, Reference, declared_types, read_file

MAX_IMPORTED = 1000  # namespaces in one file


def check(
    project: CsharpProject,
    registry: NugetRegistry,
    locate: bool = True,
    upgrade: Upgrade | None = None,
) -> Result:
    def read(newer: list[PinnedReleases[Any, Any]], result: Result) -> Iterator[Usage]:
        files: list[Found] = []
        unread: list[Path] = []
        for path in project.sources:
            try:
                files.append(read_file(path))
            except (OSError, RecursionError, MemoryError) as exc:
                result.unparsed.append((path, str(exc)))
                unread.append(path)
        if not newer:
            return
        packages = [releases.current for releases in newer]
        newest = [releases.package(releases.versions[-1]) for releases in newer]
        yield from _Resolver(project, files, unread, packages, newest).usages()

    return check_pinned(project, registry, read, locate, upgrade=upgrade)


@dataclass(frozen=True)
class _Scope:
    """What names can mean in a file."""

    inner: frozenset[str]  # namespaces that are searched first
    outer: frozenset[str]
    aliases: dict[str, str]
    own: tuple[set[str], ...]  # types of the project
    values: tuple[set[str], ...]

    def is_own(self, name: str) -> bool:
        return any(name in names for names in self.own)

    def is_value(self, name: str) -> bool:
        return any(name in names for names in self.values)

    def without(self, names: set[str]) -> _Scope:
        aliases = {a: b for a, b in self.aliases.items() if a not in names}
        return replace(self, inner=self.inner - names, outer=self.outer - names, aliases=aliases)


@dataclass(frozen=True)
class _Fits:
    names: set[str] = field(default_factory=set)
    text: str = ""
    scope: _Scope | None = None  # where it could be found as well
    by_using: bool = False

    def __bool__(self) -> bool:
        return bool(self.names)


class _Resolver:
    def __init__(
        self,
        project: CsharpProject,
        files: list[Found],
        unread: list[Path],
        packages: list[NugetPackage],
        newest: list[NugetPackage],
    ) -> None:
        self.files = files
        self.packages = packages
        self.newest = newest
        self.usings = set(project.usings)
        self.aliases = dict(project.aliases)
        self.declared: set[str] = set()
        self.shared: set[str] = set()
        self.conditional: set[str] = set()  # of what counts for all files
        for found in files:
            self.usings |= found.global_usings
            self.aliases |= found.global_aliases
            self.declared |= found.types
            self.shared |= found.shared
            names = found.global_usings | found.global_aliases.keys()
            self.conditional |= found.conditional & names
        self.conditional -= project.usings
        for path in (*unread, *project.related):
            self.declared |= declared_types(path)
        self.moved: dict[tuple[str, str, frozenset[str], frozenset[str]], bool] = {}
        self.namespaces = {
            namespace
            for package in packages
            for item in package.types.values()
            if item.visible and (namespace := item.namespace)
        }
        self.spaces = {
            ".".join(parts[:count])
            for parts in (namespace.split(".") for namespace in self.namespaces)
            for count in range(1, len(parts) + 1)
        }

    def usages(self) -> Iterator[Usage]:
        for found in self.files:
            inner = set(found.inner_usings)
            for namespace in found.namespaces:
                parts = namespace.split(".")
                inner |= {".".join(parts[:i]) for i in range(1, len(parts) + 1)}
            scope = _Scope(
                frozenset(inner),
                frozenset(found.usings | self.usings),
                self.aliases | found.aliases,
                (self.declared, found.parameters),
                (self.shared, found.values),
            )
            always = found.usings | found.inner_usings | found.aliases.keys()
            conditional = found.conditional | (self.conditional - (always - found.conditional))
            surely = scope.without(conditional) if conditional else None
            # Other usings than those that the reader knows can also hide a type.
            unknown = bool(found.inner_usings - self.namespaces)
            for reference in found.references:
                names = list(self._names(reference, scope, unknown))
                is_sure = not surely or names == list(self._names(reference, surely, unknown))
                for name, position in names:
                    line, column = found.place(position)
                    guarded = not is_sure or reference.position in found.guarded
                    yield Usage(name, found.path, line, column, guarded)

    def _names(
        self, reference: Reference, scope: _Scope, unknown: bool
    ) -> Iterator[tuple[Name, int]]:
        parts = reference.parts
        if reference.kind == "attribute":
            long = (*parts[:-1], f"{parts[-1]}Attribute")
            if len(parts) == 1 and (scope.is_own(parts[0]) or scope.is_own(long[0])):
                return
            fits = self._fits(long, scope) or self._fits(parts, scope)
            if owner := self._only(fits, unknown):
                yield Name(owner), reference.position
            return
        if reference.kind == "pattern" and scope.is_value(parts[0]):
            return
        if reference.kind in ("type", "pattern"):
            if owner := self._type(parts, scope, unknown):
                yield Name(owner), reference.position
                for setting, position in reference.settings:
                    yield Name(owner, setting), position
            return
        # A.B.C can be a type, something in a type, or in a value. The longest one counts.
        if scope.is_value(parts[0]):
            return
        for count in range(len(parts) - 1, 0, -1):
            owner = self._type(parts[:count], scope, unknown)
            if not owner:
                continue
            name = Name(owner, parts[count])
            if any(p.declares(owner) and p.is_static(name) for p in self.packages):
                yield Name(owner), reference.position
                yield name, reference.position
            return

    def _type(self, parts: tuple[str, ...], scope: _Scope, unknown: bool) -> str | None:
        """The full name, if exactly one type of the packages fits."""
        return self._only(self._fits(parts, scope), unknown)

    def _fits(self, parts: tuple[str, ...], scope: _Scope) -> _Fits:
        first = parts[0].partition("<")[0]
        if first in scope.aliases:
            full = ".".join((scope.aliases[first], *parts[1:]))
            return _Fits({full} if self._has(full) else set())
        if scope.is_own(first):
            return _Fits()
        text = ".".join(parts)
        # A file can import a lot, so only look where the packages have something.
        spaces = scope.inner & self.spaces
        inner = {full for space in spaces if self._has(full := f"{space}.{text}")}
        if inner:
            return _Fits(inner, text, scope)
        outer = {
            full for space in scope.outer & self.spaces if self._has(full := f"{space}.{text}")
        }
        if "." in text and self._has(text):
            return _Fits(outer | {text}, text, scope)
        return _Fits(outer, text, scope, by_using=True)

    def _only(self, fits: _Fits, unknown: bool) -> str | None:
        if len(fits.names) != 1 or (unknown and fits.by_using):
            return None
        full = next(iter(fits.names))
        if not (scope := fits.scope):
            return full
        key = full, fits.text, scope.inner, scope.outer
        if key not in self.moved:
            others = {f"{space}.{fits.text}" for space in scope.inner | scope.outer}
            self.moved[key] = self._moved(full, others - {full})
        return None if self.moved[key] else full

    def _moved(self, full: str, others: set[str]) -> bool:
        """A type that moved to another imported namespace or package is still found."""
        if len(others) > MAX_IMPORTED:
            return True  # Too many to look at, so be careful.
        if any(package.has(other) for package in self.newest for other in others):
            return True
        for current, newest in zip(self.packages, self.newest, strict=True):
            if not current.declares(full) or newest.has(full):
                continue
            if any(package.has(full) for package in self.newest):
                return True  # Another package has it now.
            if any(newest.elsewhere(other) for other in others):
                return True
        return False

    def _has(self, name: str) -> bool:
        return any(p.declares(name) and p.state(Name(name)) is State.EXISTS for p in self.packages)
