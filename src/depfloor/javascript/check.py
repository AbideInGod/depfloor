"""Compare what a JavaScript project imports with both ends of each range."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from ..api import ArchiveError
from ..check import Loaded, Result, compare
from ..index import PackageIndexError, TooLargeError
from ..usage import Usage
from .package import JsPackage, JsSymbol, package_name
from .project import JsDependency, JsProject
from .registry import Registry
from .semver import SemVer
from .usage import find_usages


class NpmReleases(Loaded[SemVer, JsPackage]):
    """The versions of one dependency that its declared ranges allow."""

    def __init__(self, dependency: JsDependency, registry: Registry) -> None:
        super().__init__()
        self.name = dependency.name
        self.declared = dependency.declared
        self.registry = registry
        self.tarballs, latest = registry.releases(dependency.name)
        allowed = sorted({v for r in dependency.ranges for v in r.filter(self.tarballs)})
        # npm installs the release tagged "latest", if the range allows it.
        self.versions = [v for v in allowed if v <= latest] if latest in allowed else allowed

    def load(self, version: SemVer) -> JsPackage:
        return self.registry.package(self.tarballs[version])

    def may_have(self, symbol: JsSymbol) -> bool:
        return package_name(symbol.specifier) == self.name


def check(
    project: JsProject, registry: Registry, locate: bool = True, between: bool = False
) -> Result:
    result = Result(skipped=list(project.skipped))
    declared = {d.name: d for d in project.dependencies if d.name not in project.ignore}
    by_symbol: dict[JsSymbol, list[Usage]] = defaultdict(list)
    for path in project.sources:
        try:
            usages = find_usages(path)
        except (OSError, RecursionError, MemoryError) as exc:
            result.unparsed.append((path, str(exc)))
            continue
        for usage in usages:
            if package_name(usage.symbol.specifier) in declared:
                by_symbol[usage.symbol].append(usage)
    imported = {
        package_name(s.specifier)
        for s, uses in by_symbol.items()
        if not all(u.guarded for u in uses)
    }

    def load(dependency: JsDependency) -> NpmReleases | Exception | str | None:
        if dependency.name not in imported:
            return None
        if not dependency.has_floor:
            return "no lower bound declared"
        try:
            releases = NpmReleases(dependency, registry)
            if not releases.versions:
                return "no matching release in the registry"
            releases.package(releases.versions[0])
            releases.package(releases.versions[-1])
            return releases
        except TooLargeError as exc:
            return str(exc)
        except (PackageIndexError, ArchiveError) as exc:
            return exc

    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(load, declared.values()))
    ready = result.sort(zip(declared, loaded, strict=True))
    compare(by_symbol, ready, result, project.ignore, locate, between)
    return result
