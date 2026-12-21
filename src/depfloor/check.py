"""Compare what the code uses with both ends of each declared range."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import Version

from .api import ArchiveError, Package, State, Symbol, read_sdist, read_wheel, wheel_package
from .index import Archive, Index, PackageIndexError, TooLargeError
from .project import Dependency, Project
from .usage import Usage, find_flags, find_usages

UNPARSABLE = (OSError, SyntaxError, ValueError, RecursionError, MemoryError)


@dataclass
class Finding:
    """``symbol`` exists at one end of the declared range but not at the other."""

    package: str
    declared: str
    symbol: Symbol
    kind: str  # "too-new": missing at the floor. "removed": missing at the newest.
    broken: Version
    works: Version
    boundary: Version | None  # first version with (or, if removed, without) the symbol
    usages: list[Usage]


@dataclass
class Result:
    findings: list[Finding] = field(default_factory=list)
    checked: list[tuple[str, Version, Version]] = field(default_factory=list)
    unused: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    unparsed: list[tuple[Path, str]] = field(default_factory=list)


class Releases:
    """The versions of one dependency that its declared range allows."""

    def __init__(self, dependency: Dependency, index: Index) -> None:
        self.dependency = dependency
        self.index = index
        available = index.releases(dependency.name, dependency.pythons)
        self.archives: dict[Version, Archive] = {
            v: available[v] for v in dependency.allowed(available)
        }
        self.versions = list(self.archives)
        self._packages: dict[Version, Package] = {}

    def top_level(self) -> set[str]:
        """Importable names at both ends, with as little downloading as possible."""
        found: set[str] = set()
        for version in {self.versions[0], self.versions[-1]}:
            names = self.index.listing(self.archives[version])
            package = wheel_package(dict.fromkeys(names)) if names else self.package(version)
            found |= package.top_level
        return found

    def package(self, version: Version) -> Package:
        if version not in self._packages:
            archive = self.archives[version]
            data = self.index.fetch(archive)
            self._packages[version] = (
                read_wheel(data) if archive.is_wheel else read_sdist(data, archive.filename)
            )
        return self._packages[version]


def check(project: Project, index: Index, locate: bool = True) -> Result:
    result = Result(skipped=list(project.skipped))
    by_symbol: dict[Symbol, list[Usage]] = defaultdict(list)
    flags: set[str] = set()
    parsed: list[Path] = []
    for path in project.sources:
        try:
            flags |= find_flags(path)
            parsed.append(path)
        except UNPARSABLE as exc:
            result.unparsed.append((path, str(exc)))
    for path in parsed:
        try:
            usages = find_usages(path, flags)
        except UNPARSABLE as exc:
            result.unparsed.append((path, str(exc)))
            continue
        for usage in usages:
            if usage.symbol.module[0] not in project.own_modules:
                by_symbol[usage.symbol].append(usage)

    ignored = {canonicalize_name(entry) for entry in project.ignore}
    dependencies = [d for d in project.dependencies if d.name not in ignored]
    imported = {symbol.module[0] for symbol in by_symbol}

    def load(dependency: Dependency) -> Releases | Exception | str | None:
        """The releases, why there are none, or None if they are not imported."""
        try:
            releases = Releases(dependency, index)
            if not releases.versions:
                return "no matching release on the index"
            if imported.isdisjoint(releases.top_level()):
                return None
            if not dependency.has_floor:
                return "no lower bound declared"
            releases.package(releases.versions[0])
            releases.package(releases.versions[-1])
            return releases
        except TooLargeError as exc:
            return str(exc)
        except (PackageIndexError, ArchiveError) as exc:
            return exc

    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(load, dependencies))

    ready: list[Releases] = []
    for dependency, outcome in zip(dependencies, loaded, strict=True):
        if outcome is None:
            result.unused.append(dependency.name)
        elif isinstance(outcome, Exception):
            result.failed.append((dependency.name, str(outcome)))
        elif isinstance(outcome, str):
            result.skipped.append((dependency.name, outcome))
        else:
            ready.append(outcome)
            result.checked.append((dependency.name, outcome.versions[0], outcome.versions[-1]))

    for symbol, usages in by_symbol.items():
        hits = [f for r in ready if (f := _compare(r, symbol, usages))]
        providers = sum(
            State.EXISTS in (r.package(v).state(symbol) for v in (r.versions[0], r.versions[-1]))
            for r in ready
        )
        # Two distributions can share a namespace; then we cannot tell who is at fault.
        if len(hits) == 1 and providers == 1:
            result.findings.append(hits[0])

    result.findings = _unhandled(_without_consequences(result.findings), project.ignore)
    if locate:
        by_name = {r.dependency.name: r for r in ready}
        for finding in result.findings:
            finding.boundary = _locate(by_name[finding.package], finding)
    result.findings.sort(key=lambda f: (f.package, f.kind, str(f.symbol)))
    result.checked.sort()
    result.skipped.sort()
    return result


def _unhandled(findings: list[Finding], ignore: set[str]) -> list[Finding]:
    """Drop what the author guards against (per file) or ignores (everywhere)."""
    kept = []
    for finding in findings:
        names = [".".join(finding.symbol.path[:i]) for i in range(1, len(finding.symbol.path) + 1)]
        if ignore & {str(finding.symbol), *names}:
            continue
        guarded = {u.path for u in finding.usages if u.guarded}
        finding.usages = [u for u in finding.usages if u.path not in guarded]
        if finding.usages:
            kept.append(finding)
    return kept


def _compare(releases: Releases, symbol: Symbol, usages: list[Usage]) -> Finding | None:
    floor, newest = releases.versions[0], releases.versions[-1]
    states = releases.package(floor).state(symbol), releases.package(newest).state(symbol)
    dependency = releases.dependency
    if states == (State.MISSING, State.EXISTS):
        kind, broken, works = "too-new", floor, newest
    elif states == (State.EXISTS, State.MISSING):
        kind, broken, works = "removed", newest, floor
    else:
        return None
    return Finding(dependency.name, dependency.declared, symbol, kind, broken, works, None, usages)


def _without_consequences(findings: list[Finding]) -> list[Finding]:
    """If ``pkg.a`` is missing, do not also report ``pkg.a.b`` or ``pkg.a(x=)``."""
    paths = {(f.kind, f.symbol.path) for f in findings if not f.symbol.keyword}

    def is_root(finding: Finding) -> bool:
        path = finding.symbol.path
        shortest = len(path) if finding.symbol.keyword else len(path) - 1
        return not any((finding.kind, path[:i]) in paths for i in range(1, shortest + 1))

    # `import a.b` and `from a import b` are different lookups of the same thing.
    merged: dict[tuple[str, str], Finding] = {}
    for finding in filter(is_root, findings):
        known = merged.setdefault((finding.kind, str(finding.symbol)), finding)
        if known is not finding:
            known.usages = sorted({*known.usages, *finding.usages}, key=_position)
    return list(merged.values())


def _position(usage: Usage) -> tuple[Path, int, int, bool]:
    return usage.path, usage.line, usage.column, usage.guarded


def _locate(releases: Releases, finding: Finding) -> Version | None:
    """Bisect for the release that added or removed the symbol."""
    versions = releases.versions
    before = State.MISSING if finding.kind == "too-new" else State.EXISTS
    after = State.EXISTS if finding.kind == "too-new" else State.MISSING

    def state(position: int) -> State:
        try:
            return releases.package(versions[position]).state(finding.symbol)
        except (PackageIndexError, ArchiveError):
            return State.UNKNOWN

    low, high = 0, len(versions) - 1
    while high - low > 1:
        middle = (low + high) // 2
        if state(middle) is before:
            low = middle
        elif state(middle) is after:
            high = middle
        else:
            return None
    return versions[high]


def suggested_floors(result: Result) -> dict[str, Version]:
    """The lowest version that satisfies every located ``too-new`` finding."""
    floors: dict[str, Version] = {}
    unknown = set()
    for finding in result.findings:
        if finding.kind != "too-new":
            continue
        if finding.boundary is None:
            unknown.add(finding.package)
        else:
            current = floors.get(finding.package, finding.boundary)
            floors[finding.package] = max(current, finding.boundary)
    return {name: v for name, v in floors.items() if name not in unknown}
