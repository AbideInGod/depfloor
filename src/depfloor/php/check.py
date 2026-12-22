"""Compare what a PHP project uses with both ends of each range."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from ..api import ArchiveError, State
from ..check import Loaded, Result, compare
from ..index import PackageIndexError, TooLargeError
from ..upgrade import Upgrade
from ..usage import Usage
from .package import Autoload, PhpPackage, PhpSymbol
from .project import PhpDependency, PhpProject
from .registry import PhpRegistry
from .usage import Found, read_file
from .version import PhpVersion


class PhpReleases(Loaded[PhpVersion, PhpPackage]):
    """The versions of one dependency that its declared range allows."""

    def __init__(
        self, dependency: PhpDependency, registry: PhpRegistry, upgrade: Upgrade | None = None
    ) -> None:
        super().__init__()
        self.pinned = upgrade is not None
        self.name = dependency.name
        self.declared = dependency.declared
        self.registry = registry
        self.archives = registry.releases(dependency.name)
        self.versions = dependency.filter(self.archives)
        if upgrade and self.versions:
            self.versions = upgrade.choose(self.name, self.versions, self.archives)
        self._mine: dict[PhpSymbol, bool] = {}
        ends = {self.versions[0], self.versions[-1]} if self.versions else set()
        self.autoloads: list[Autoload] = [self.archives[v].autoload for v in ends]

    def load(self, version: PhpVersion) -> PhpPackage:
        return self.registry.package(self.archives[version])

    def in_namespace(self, symbol: PhpSymbol) -> bool:
        """Whether the class could be one of these, without looking at the files."""
        if "\\" not in symbol.name:
            return any(a.files or a.classmap or a.psr0 for a in self.autoloads)
        return any(a.may_have(symbol.name) or a.classmap for a in self.autoloads)

    def may_have(self, symbol: PhpSymbol) -> bool:
        """Many packages can share a namespace, so one end must surely have it."""
        whole = PhpSymbol(symbol.name, kind="function" if symbol.kind == "function" else "class")
        if whole not in self._mine:
            self._mine[whole] = self.in_namespace(whole) and any(
                self.package(v).state(whole) is State.EXISTS
                for v in (self.versions[0], self.versions[-1])
            )
        return self._mine[whole]


def check(
    project: PhpProject,
    registry: PhpRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    result = Result(skipped=list(project.skipped))
    ignored = {name.lower() for name in project.ignore}
    dependencies = [d for d in project.dependencies if d.name not in ignored]
    files: dict[Path, Found] = {}
    for path in project.sources:
        try:
            files[path] = read_file(path)
        except (OSError, RecursionError, MemoryError) as exc:
            result.unparsed.append((path, str(exc)))
    declared = {name for found in files.values() for name in found.declared}
    by_symbol: dict[PhpSymbol, list[Usage]] = defaultdict(list)
    for found in files.values():
        for usage in found.usages:
            name = usage.symbol.name.lower()
            if name not in declared and declared.isdisjoint(found.first.get(name, ())):
                by_symbol[usage.symbol].append(usage)
    needed = [s for s, uses in by_symbol.items() if not all(u.guarded for u in uses)]

    def load(dependency: PhpDependency) -> PhpReleases | Exception | str | None:
        try:
            releases = PhpReleases(dependency, registry, upgrade)
            if not releases.versions:
                return "no matching release on Packagist"
            if not any(releases.in_namespace(symbol) for symbol in needed):
                return None
            if not dependency.has_floor and not upgrade:
                return "no lower bound declared"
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
    ready = result.sort(zip((d.name for d in dependencies), loaded, strict=True))
    result.unused += project.unused
    packages = {
        prefix.lower(): releases.name
        for releases in ready
        if isinstance(releases, PhpReleases)
        for autoload in releases.autoloads
        for prefix, _ in (*autoload.psr4, *autoload.psr0)
        if prefix
    }
    handled = _Handled(files, packages)
    for symbol, uses in by_symbol.items():
        by_symbol[symbol] = [
            u if u.guarded or not handled.has(symbol, u.path) else replace(u, guarded=True)
            for u in uses
        ]
    compare(by_symbol, ready, result, project.ignore, locate, between)
    unread = {name for name, _ in result.skipped}
    findings, result.findings = result.findings, []
    for finding in findings:
        if _may_have_moved(finding.symbol, unread, registry):
            result.unsure.append((finding.package, str(finding.symbol)))
        else:
            result.findings.append(finding)
    result.only(upgrade)
    return result


def _may_have_moved(symbol: PhpSymbol, unread: set[str], registry: PhpRegistry) -> bool:
    """Whether a dependency that could not be checked may have the class instead."""
    if symbol.member or symbol.keyword:
        return False
    for name in unread:
        try:
            releases = registry.releases(name)
        except PackageIndexError:
            continue
        autoloads = {id(r.autoload): r.autoload for r in releases.values()}
        if any(autoload.may_have(symbol.name) for autoload in autoloads.values()):
            return True
    return False


class _Handled:
    """Finds out for which packages a project handles several versions, and where.

    If a file asks whether something of a package exists, it knows that versions differ. The
    classes of the project that the same function names may be there for one of the versions.
    """

    def __init__(self, files: dict[Path, Found], packages: dict[str, str]) -> None:
        self.packages = packages  # by namespace
        self.prefixes = sorted(packages, key=len, reverse=True)
        self.everywhere = {name for found in files.values() for name in found.asked if name}
        self.namespaces = {_namespace(name) for name in self.everywhere} - {""}
        self.at = {path: {self._package(n) for n in f.asked} for path, f in files.items()}
        home = {name: path for path, found in files.items() for name in found.declared}
        chosen: dict[Path, set[str]] = defaultdict(set)
        for found in files.values():
            for asked, named in found.choices:
                for name in named & home.keys():
                    chosen[home[name]].update(map(self._package, asked))
        for path, handled in chosen.items():
            self.at[path] |= handled
            # What is only there for one version may have helpers.
            for name in files[path].mentioned & home.keys():
                self.at[home[name]] |= handled

    def _package(self, name: str) -> str:
        for prefix in self.prefixes:
            if name.startswith(prefix + "\\"):
                return self.packages[prefix]
        return name.partition("\\")[0]

    def has(self, symbol: PhpSymbol, path: Path) -> bool:
        name = symbol.name.lower()
        packages = self.at.get(path, set())
        if name in self.everywhere or _namespace(name) in self.namespaces:
            return True
        return "" in packages or self._package(name) in packages


def _namespace(name: str) -> str:
    """The namespace of a class, unless it is one that a whole package shares."""
    return name.rpartition("\\")[0] if name.count("\\") > 3 else ""
