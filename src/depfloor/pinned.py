"""Check languages whose tools install the version that a project names, not the newest.

There, a version that is too low does not even compile. What can still go wrong is an
upgrade, which another dependency can cause, too. So this compares the version that a project
names with the newest one of the same major version.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .api import ArchiveError, State
from .check import Loaded, Releases, Result, compare
from .index import PackageIndexError, TooLargeError
from .upgrade import Upgrade
from .usage import Usage


@dataclass(frozen=True)
class Name:
    """Something public: a package or class by its full name, or what is directly in it."""

    owner: str
    member: str | None = None
    field: str | None = None  # of the member
    keyword: str | None = None  # not used, but other languages have it

    @property
    def path(self) -> tuple[str, ...]:
        return tuple(part for part in (self.owner, self.member, self.field) if part)

    def __str__(self) -> str:
        return ".".join(self.path)


@dataclass
class PinnedDependency:
    name: str  # as the registry calls it
    version: str  # as the project declares it


@dataclass
class PinnedProject:
    root: Path
    dependencies: list[PinnedDependency]
    sources: list[Path]
    ignore: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)


class PinnedPackage(Protocol):
    def state(self, symbol: Name, /) -> State: ...


class PinnedRegistry[V, P: PinnedPackage](Protocol):
    def upgrades(self, dependency: PinnedDependency, /) -> list[V]:
        """The version that the project names, and all newer ones that it could get.

        Only stable ones of the same major version, sorted. Raises ``PackageIndexError``, or
        ``ValueError`` with the reason if the declared version cannot be used.
        """
        ...

    def package(self, name: str, version: V, /) -> P: ...


class PinnedReleases[V, P: PinnedPackage](Loaded[V, P]):
    pinned = True

    def __init__(
        self,
        dependency: PinnedDependency,
        registry: PinnedRegistry[V, P],
        upgrade: Upgrade | None = None,
    ) -> None:
        super().__init__()
        self.name = dependency.name
        self.declared = dependency.version
        self.registry = registry
        self.versions = registry.upgrades(dependency)
        if upgrade:
            self.versions = upgrade.choose(self.name, self.versions[:1], self.versions)

    def load(self, version: V) -> P:
        return self.registry.package(self.name, version)

    @property
    def current(self) -> P:
        return self.package(self.versions[0])

    def may_have(self, symbol: Name) -> bool:
        return self.current.state(symbol) is State.EXISTS


# Lists what the sources use, given the dependencies that have a newer version.
Reader = Callable[[list[PinnedReleases[Any, Any]], Result], Iterable[Usage]]


def check(
    project: PinnedProject,
    registry: PinnedRegistry[Any, Any],
    read: Reader,
    locate: bool = True,
    is_used: Callable[[str], bool] = lambda name: True,
    upgrade: Upgrade | None = None,
) -> Result:
    """``is_used`` may tell that a dependency need not be downloaded."""
    result = Result(skipped=list(project.skipped))
    dependencies = [d for d in project.dependencies if d.name not in project.ignore]

    def load(
        dependency: PinnedDependency,
    ) -> PinnedReleases[Any, Any] | Exception | str | None:
        if not is_used(dependency.name) or (upgrade and not upgrade.wants(dependency.name)):
            return None
        try:
            releases = PinnedReleases(dependency, registry, upgrade)
            if len(releases.versions) > 1:
                releases.package(releases.versions[0])
                releases.package(releases.versions[-1])
            return releases
        except (TooLargeError, ValueError) as exc:
            return str(exc)
        except (PackageIndexError, ArchiveError) as exc:
            return exc

    if upgrade:
        upgrade.require(d.name for d in dependencies)
    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(load, dependencies))
    names = [d.name for d in dependencies]
    ready: list[Releases] = result.sort(zip(names, loaded, strict=True))
    newer = [r for r in ready if isinstance(r, PinnedReleases) and len(r.versions) > 1]
    by_symbol: dict[Name, list[Usage]] = defaultdict(list)
    for usage in read(newer, result):
        by_symbol[usage.symbol].append(usage)
    compare(by_symbol, list(newer), result, project.ignore, locate)
    result.only(upgrade)
    return result
