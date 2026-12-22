"""Compare what a Rust project uses with both ends of each range."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from ..api import ArchiveError
from ..check import Loaded, Result, compare
from ..index import PackageIndexError, TooLargeError
from ..javascript.semver import SemVer
from ..upgrade import Upgrade
from ..usage import Usage
from .crate import Crate, RustSymbol
from .project import RustDependency, RustProject
from .registry import CrateRegistry
from .usage import find_usages, test_files, trait_functions


class CrateReleases(Loaded[SemVer, Crate]):
    """The versions of one dependency that its declared ranges allow."""

    def __init__(
        self, dependency: RustDependency, registry: CrateRegistry, upgrade: Upgrade | None = None
    ) -> None:
        super().__init__()
        self.pinned = upgrade is not None
        self.name = dependency.label
        self.declared = dependency.declared
        self.registry = registry
        self.crate = dependency.name
        self.archives = registry.releases(dependency.package)
        self.versions = sorted({v for r in dependency.ranges for v in r.filter(self.archives)})
        if upgrade and self.versions:
            self.versions = upgrade.choose(dependency.package, self.versions, self.archives)

    def load(self, version: SemVer) -> Crate:
        return self.registry.package(self.archives[version])

    def may_have(self, symbol: RustSymbol) -> bool:
        return symbol.path[0] == self.crate


def check(
    project: RustProject,
    registry: CrateRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    result = Result(skipped=list(project.skipped))
    ignored = {name.replace("-", "_") for name in project.ignore}
    dependencies = [d for d in project.dependencies if d.name not in ignored]
    names = {d.name for d in dependencies}
    by_symbol: dict[RustSymbol, list[Usage]] = defaultdict(list)
    tests = set()
    added: set[str] = set()
    for path in project.sources:
        try:
            tests |= test_files(path)
            added |= trait_functions(path)
        except (OSError, RecursionError, MemoryError):
            continue  # Reported below.
    for path in project.sources:
        if tests & {path, *path.parents}:
            continue
        try:
            usages = find_usages(path, names)
        except (OSError, RecursionError, MemoryError) as exc:
            result.unparsed.append((path, str(exc)))
            continue
        for usage in usages:
            parts = usage.symbol.path
            if parts[-1] in added and len(parts) > 2 and parts[-2][:1].isupper():
                continue  # A trait of the project may provide it.
            by_symbol[usage.symbol].append(usage)
    used = {s.path[0] for s, uses in by_symbol.items() if not all(u.guarded for u in uses)}

    def load(dependency: RustDependency) -> CrateReleases | Exception | str | None:
        if dependency.name not in used or (upgrade and not upgrade.wants(dependency.package)):
            return None
        if not dependency.has_floor and not upgrade:
            return "no lower bound declared"
        try:
            releases = CrateReleases(dependency, registry, upgrade)
            if not releases.versions:
                return "no matching release in the registry"
            releases.package(releases.versions[0])
            releases.package(releases.versions[-1])
            return releases
        except (TooLargeError, ValueError) as exc:
            return str(exc)
        except (PackageIndexError, ArchiveError) as exc:
            return exc

    if upgrade:
        upgrade.require(d.package for d in dependencies)
    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(load, dependencies))
    ready = result.sort(zip((d.label for d in dependencies), loaded, strict=True))
    compare(by_symbol, ready, result, project.ignore, locate, between)
    result.is_upgrade = upgrade is not None
    return result
