"""Compare what the code uses with both ends of each declared range."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from packaging.utils import canonicalize_name
from packaging.version import Version

from .api import ArchiveError, Call, Package, State, Symbol, read_sdist, read_wheel, wheel_package
from .index import Archive, Index, PackageIndexError, TooLargeError
from .project import Dependency, Project
from .unlisted import Unlisted, python
from .upgrade import Upgrade, canonical
from .usage import Usage, find_flags, find_usages

MAX_LOCATE = 40  # releases to look at for one finding
MAX_UNCLEAR = 10  # releases between the last without and the first with a symbol
MAX_BETWEEN = 40  # releases to look at between the ends of one range
UNPARSABLE = (OSError, SyntaxError, ValueError, RecursionError, MemoryError)


@dataclass
class Finding:
    """``symbol`` exists at one end of the declared range but not at the other."""

    package: str
    declared: str
    symbol: Any
    # "too-new": missing at the floor. "removed": missing at the newest.
    # "undefined": each interpreter may do something else.
    # "gap": only missing in between. "passing": only there in between.
    kind: str
    broken: Any  # versions, as the language defines them
    works: Any
    boundary: Any | None  # first version with (or, if removed, without) the symbol
    usages: list[Usage]
    floor: Any | None = None  # if too new: the first version that surely has the symbol
    where: list[Any] = field(default_factory=list)  # versions in between that differ
    # Whether all of a major version before ``floor`` may have the symbol, too.
    is_far: bool = False
    pinned: bool = False  # ``declared`` is a version, not a range: this is about an upgrade
    reason: str = ""  # why a call does not work, if the function itself exists
    instead: Any = None  # a Suggestion
    warned: str = ""  # what the last release that had it says about it
    warned_in: Any | None = None
    note: Any = None  # a Note: what the makers say about it


@dataclass
class Deprecated:
    """The newest release still has it, but says that it should not be used."""

    package: str
    version: Any
    symbol: Any
    note: str
    usages: list[Usage]


@dataclass
class Absent:
    """A name that is in neither the oldest nor the newest version that is allowed."""

    package: str
    versions: tuple[Any, Any]
    symbol: Any
    usages: list[Usage]


@dataclass
class Result:
    findings: list[Finding] = field(default_factory=list)
    checked: list[tuple[str, Any, Any]] = field(default_factory=list)
    unused: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    unparsed: list[tuple[Path, str]] = field(default_factory=list)
    versions: dict[str, list[Any]] = field(default_factory=dict)  # allowed, sorted
    between: dict[str, list[Any]] = field(default_factory=dict)  # also looked at
    names: int = 0  # that were looked up
    unsure: list[tuple[str, str]] = field(default_factory=list)  # packages, and names in them
    known: int = 0  # findings that a baseline hides, at least in part
    is_upgrade: bool = False  # ``checked`` has the versions in use and those to upgrade to
    is_unmet: bool = False  # an upgrade that was asked for could not be checked
    deprecated: list[Deprecated] = field(default_factory=list)
    unlisted: list[Unlisted] = field(default_factory=list)
    absent: list[Absent] = field(default_factory=list)
    origin: str = ""  # where the versions in use come from
    notes: list[str] = field(default_factory=list)  # what to know about this check
    releases: dict[str, Releases] = field(default_factory=dict)  # that were compared
    symbols: Mapping[Any, list[Usage]] = field(default_factory=dict)  # that the code uses
    upgrade: Upgrade | None = None

    @property
    def is_incomplete(self) -> bool:
        """Whether this must not look like a pass if nothing was found."""
        if self.failed or self.unparsed or self.is_unmet:
            return True
        return bool(self.skipped) and not self.checked

    def sort(
        self, loaded: Iterable[tuple[str, Releases | Exception | str | None]]
    ) -> list[Releases]:
        """Record why dependencies cannot be compared, and return those that can."""
        ready = []
        for name, outcome in loaded:
            if outcome is None:
                self.unused.append(name)
            elif isinstance(outcome, Exception):
                self.failed.append((name, str(outcome)))
            elif isinstance(outcome, str):
                self.skipped.append((name, outcome))
            else:
                ready.append(outcome)
                self.checked.append((name, outcome.versions[0], outcome.versions[-1]))
                self.versions[name] = outcome.versions
        return ready

    def only(self, upgrade: Upgrade | None) -> None:
        """Leave out what was only read to tell packages apart."""
        if upgrade is None:
            return
        self.is_upgrade = True
        self.upgrade = upgrade
        self.origin = upgrade.origin
        unread = {canonical(name) for name, _ in self.skipped}
        self.is_unmet = not unread.isdisjoint(upgrade.targets)
        wants = upgrade.wants
        self.checked = [entry for entry in self.checked if wants(entry[0])]
        self.skipped = [entry for entry in self.skipped if wants(entry[0])]
        self.failed = [entry for entry in self.failed if wants(entry[0])]
        self.unsure = [entry for entry in self.unsure if wants(entry[0])]
        self.unused = [name for name in self.unused if wants(name)]
        self.deprecated = [entry for entry in self.deprecated if wants(entry.package)]
        self.unlisted = []
        self.absent = []


class Answers(Protocol):
    def state(self, symbol: Any, /) -> State: ...


class Releases(Protocol):
    """The sorted versions of one dependency that its declared range allows."""

    name: str
    declared: str
    versions: list[Any]
    pinned: bool  # the project names one version, and the others are upgrades

    def package(self, version: Any, /) -> Answers: ...

    def load(self, version: Any, /) -> Answers: ...

    def may_have(self, symbol: Any, /) -> bool:
        """Whether the symbol could come from this dependency at all."""
        ...

    def owns(self, symbol: Any, /) -> bool:
        """Whether it is one of the names that this dependency is used for."""
        ...


MAX_KEPT = 256 * 1024 * 1024  # of the source code of one dependency's versions


class Loaded[V, P]:
    """Keeps the packages that were read, as most are needed more than once."""

    pinned = False

    def __init__(self) -> None:
        self._packages: dict[V, P] = {}

    def load(self, version: V) -> P:
        raise NotImplementedError

    def may_have(self, symbol: Any) -> bool:
        return True  # In Python, any distribution can have any module.

    def owns(self, symbol: Any) -> bool:
        return self.may_have(symbol)

    def package(self, version: V) -> P:
        if version in self._packages:
            self._packages[version] = found = self._packages.pop(version)  # now the latest
            return found
        found = self.load(version)
        self._packages[version] = found
        # The two that are compared most stay; drop others that were not used for longest.
        sizes = {v: getattr(p, "size", 0) for v, p in self._packages.items()}
        excess = sum(sizes.values()) - MAX_KEPT
        for old in list(sizes)[:-1]:
            if excess <= 0:
                break
            if old not in self.ends():
                excess -= sizes[old]
                del self._packages[old]
        return found

    def ends(self) -> tuple[Any, ...]:
        versions = getattr(self, "versions", None)
        return (versions[0], versions[-1]) if versions else ()


OF_CONDA = "packages of Conda were checked with the releases of the same version on PyPI"


class PythonReleases(Loaded[Version, Package]):
    """The versions of one dependency that its declared range allows."""

    def __init__(
        self, dependency: Dependency, index: Index, upgrade: Upgrade | None = None
    ) -> None:
        super().__init__()
        self.name = dependency.name
        self.declared = dependency.declared
        self.index = index
        self.pinned = upgrade is not None
        available = index.releases(dependency.name, dependency.pythons)
        self.archives: dict[Version, Archive] = available
        self.versions = dependency.allowed(available)
        if upgrade and self.versions:
            self.versions = upgrade.choose(self.name, self.versions, available)
        self.imported: set[str] = set()  # the top-level names that the project imports

    def owns(self, symbol: Symbol) -> bool:
        return symbol.module[0] in self.imported

    def top_level(self) -> tuple[set[str], set[str]]:
        """Importable names at both ends, with as little downloading as possible.

        Also returns those that are regular packages at both ends.
        """
        found: set[str] = set()
        regular: set[str] | None = None
        for version in {self.versions[0], self.versions[-1]}:
            names = self.index.listing(self.archives[version])
            package = wheel_package(dict.fromkeys(names)) if names else self.package(version)
            found |= package.top_level
            regular = package.regular if regular is None else regular & package.regular
        return found, regular or set()

    def load(self, version: Version) -> Package:
        archive = self.archives[version]
        data = self.index.fetch(archive)
        return read_wheel(data) if archive.is_wheel else read_sdist(data, archive.filename)


def check(
    project: Project,
    index: Index,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    result = Result(skipped=list(project.skipped))
    if project.is_conda:
        result.notes.append(OF_CONDA)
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
    # What is guarded everywhere cannot lead to a finding, so do not download it.
    imported = {s.module[0] for s, uses in by_symbol.items() if not all(u.guarded for u in uses)}
    providers: dict[str, list[str]] = defaultdict(list)
    known: set[str] = set()  # modules of all dependencies
    read: set[str] = set()  # dependencies whose modules are known
    used: dict[str, set[str]] = {}

    def find(dependency: Dependency) -> PythonReleases | Exception | str | None:
        """The releases, why there are none, or None if they are not needed."""
        try:
            releases = PythonReleases(dependency, index, upgrade)
            if not releases.versions:
                return "no matching release on the index"
            top_level, regular = releases.top_level()
            known.update(top_level)
            read.add(dependency.name)
            if imported.isdisjoint(top_level):
                return None
            if not dependency.has_floor and not upgrade:
                return "no lower bound declared"
            used[dependency.name] = releases.imported = imported & top_level
            for name in regular:
                providers[name].append(dependency.name)
            return releases
        except (TooLargeError, ValueError) as exc:
            return str(exc)
        except (PackageIndexError, ArchiveError) as exc:
            if project.is_conda and str(exc).startswith("HTTP 404"):
                return "is not on PyPI, only in a channel of Conda"
            return exc

    def load(
        releases: PythonReleases | Exception | str | None,
    ) -> PythonReleases | Exception | str | None:
        """Download both ends."""
        if not isinstance(releases, PythonReleases):
            return releases
        name = releases.name
        if upgrade and not upgrade.wants(name) and used[name].isdisjoint(wanted()):
            return None
        others = {o for module in used[name] for o in providers[module]} - {name}
        if others and all(len(providers[module]) > 1 for module in used[name]):
            return f"cannot be told apart from {', '.join(sorted(others))}"
        try:
            releases.package(releases.versions[0])
            releases.package(releases.versions[-1])
            return releases
        except TooLargeError as exc:
            return str(exc)
        except (PackageIndexError, ArchiveError) as exc:
            return exc

    def wanted() -> set[str]:
        """The modules of what is upgraded, which other packages may have, too."""
        return {
            m for name, modules in used.items() if upgrade and upgrade.wants(name) for m in modules
        }

    if upgrade:
        upgrade.require(d.name for d in dependencies)
    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(load, list(pool.map(find, dependencies))))

    ready = result.sort(zip((d.name for d in dependencies), loaded, strict=True))
    compare(by_symbol, ready, result, project.ignore, locate, between)
    if not project.skipped and read == {d.name for d in project.dependencies}:
        by_module: dict[str, list[Usage]] = defaultdict(list)
        for symbol, uses in by_symbol.items():
            by_module[symbol.module[0]] += uses
        result.unlisted = python(by_module, known, project.root, project.ignore)
    result.only(upgrade)
    return result


def compare(
    by_symbol: Mapping[Any, list[Usage]],
    ready: list[Releases],
    result: Result,
    ignore: set[str],
    locate: bool,
    between: bool = False,
) -> None:
    """Add a finding for each symbol that only some releases in a range have."""
    result.releases = {r.name: r for r in ready}
    result.symbols = by_symbol
    unsure: dict[Any, str] = {}
    for symbol, usages in by_symbol.items():
        possible = [r for r in ready if r.may_have(symbol)]
        hits = [f for r in possible if (f := _compare(r, symbol, usages))]
        sources = sum(
            State.EXISTS in (r.package(v).state(symbol) for v in (r.versions[0], r.versions[-1]))
            for r in possible
        )
        owners = [r for r in possible if r.owns(symbol)]
        # Most calls cannot be judged for sure; their names are counted already.
        if owners and not is_quiet(symbol) and not all(u.guarded for u in usages):
            result.names += 1
            if not hits and (name := _unsure(owners, symbol)):
                unsure[symbol] = name
        # Two distributions can share a namespace; then we cannot tell who is at fault.
        if len(hits) == 1 and sources == 1 and not _is_shared(symbol, possible, hits[0].package):
            result.findings.append(hits[0])
        elif not hits and len(owners) == 1:
            _note_deprecated(owners[0], symbol, usages, result, ignore)
            if len(possible) == 1:
                _note_absent(owners[0], symbol, usages, result, ignore)
    result.deprecated.sort(key=lambda d: (d.package, str(d.symbol)))
    paths = {a.symbol.path for a in result.absent}
    result.absent = sorted(
        # If a class is not there, neither are its methods.
        (
            a
            for a in result.absent
            if not any(a.symbol.path[:i] in paths for i in range(1, len(a.symbol.path)))
        ),
        key=lambda a: (a.package, str(a.symbol)),
    )
    result.unsure = _first_unsure(unsure, ignore)
    if between:
        for releases in ready:
            _look_between(releases, by_symbol, ready, result)

    result.findings = _unhandled(_without_consequences(result.findings), ignore)
    if locate:
        by_name = {r.name: r for r in ready}
        for finding in result.findings:
            if finding.kind in ("too-new", "removed"):
                _locate(by_name[finding.package], finding)
    result.findings.sort(key=lambda f: (f.package, f.kind, str(f.symbol)))
    result.checked.sort()
    result.skipped.sort()


# The C code of these adds names when it runs.
FILLED = {("psycopg2", "errors")}


def _note_absent(
    releases: Releases, symbol: Any, usages: list[Usage], result: Result, ignore: set[str]
) -> None:
    if not isinstance(symbol, Symbol) or symbol.keyword or symbol.path[:2] in FILLED:
        return
    ends = releases.versions[0], releases.versions[-1]
    if any(releases.package(v).state(symbol) is not State.MISSING for v in ends):
        return
    names = {".".join(symbol.path[:i]) for i in range(1, len(symbol.path) + 1)}
    guarded = {u.path for u in usages if u.guarded}
    usages = [u for u in usages if u.path not in guarded]
    if usages and not ignore & {str(symbol), *names}:
        result.absent.append(Absent(releases.name, ends, symbol, usages))


def _note_deprecated(
    releases: Releases, symbol: Any, usages: list[Usage], result: Result, ignore: set[str]
) -> None:
    newest = releases.versions[-1]
    package = releases.package(newest)
    ask = getattr(package, "deprecated", None)
    if ask is None or symbol.keyword or package.state(symbol) is not State.EXISTS:
        return
    note = ask(symbol)
    names = {".".join(symbol.path[:i]) for i in range(1, len(symbol.path) + 1)}
    if note is None or ignore & {str(symbol), *names}:
        return
    guarded = {u.path for u in usages if u.guarded}
    usages = [u for u in usages if u.path not in guarded]
    known = [d for d in result.deprecated if str(d.symbol) == str(symbol)]
    if known:
        known[0].usages = sorted({*known[0].usages, *usages}, key=_position)
    elif usages:
        result.deprecated.append(Deprecated(releases.name, newest, symbol, note, usages))


def _is_shared(symbol: Any, possible: list[Releases], package: str) -> bool:
    """Whether another package has the function, but it is unclear what that one accepts."""
    if not symbol.keyword:
        return False
    function = replace(symbol, keyword=None)
    return any(
        r.package(v).state(function) is not State.MISSING
        for r in possible
        if r.name != package and r.owns(symbol)
        for v in (r.versions[0], r.versions[-1])
    )


def _unsure(possible: list[Releases], symbol: Any) -> str | None:
    """The package in which a symbol may or may not be, unless another surely has it."""
    found = None
    for releases in possible:
        ends = releases.versions[0], releases.versions[-1]
        states = {releases.package(v).state(symbol) for v in ends}
        if states == {State.EXISTS}:
            return None
        if State.UNKNOWN in states:
            found = found or releases.name
    return found


def _first_unsure(unsure: dict[Any, str], ignore: set[str]) -> list[tuple[str, str]]:
    """Without what is ignored, or part of something else that is unsure."""
    paths = {symbol.path for symbol in unsure if not symbol.keyword}
    found = set()
    for symbol, name in unsure.items():
        path = symbol.path
        above = [path[:i] for i in range(1, len(path) + bool(symbol.keyword))]
        named = {str(symbol), *(".".join(path[: i + 1]) for i in range(len(path)))}
        if paths.isdisjoint(above) and not ignore & named:
            found.add((name, str(symbol)))
    return sorted(found)


def last_of_each_minor(versions: list[Any]) -> list[Any]:
    return list({tuple(v.release[:2]): v for v in versions}.values())


def _between(versions: list[Any]) -> list[Any]:
    """The last release of each minor series, but not the ends of the range."""
    found = [v for v in last_of_each_minor(versions) if v not in (versions[0], versions[-1])]
    if len(found) > MAX_BETWEEN:
        found = [found[i * len(found) // MAX_BETWEEN] for i in range(MAX_BETWEEN)]
    return found


def _look_between(
    releases: Releases,
    by_symbol: Mapping[Any, list[Usage]],
    ready: list[Releases],
    result: Result,
) -> None:
    """Add what both ends agree on, but not the releases in between."""
    first, last = releases.package(releases.versions[0]), releases.package(releases.versions[-1])
    others = [r for r in ready if r is not releases]
    agreed: dict[Any, State] = {}
    for symbol, usages in by_symbol.items():
        if is_call(symbol) or not releases.may_have(symbol):
            continue
        state = first.state(symbol)
        if state is State.UNKNOWN or state is not last.state(symbol):
            continue
        elsewhere = any(
            r.package(v).state(symbol) is State.EXISTS
            for r in others
            if r.may_have(symbol)
            for v in (r.versions[0], r.versions[-1])
        )
        if elsewhere or all(u.guarded for u in usages):
            continue
        agreed[symbol] = state

    def differing(version: Any) -> set[Any] | None:
        try:
            package = releases.load(version)
        except (PackageIndexError, ArchiveError):
            return None
        opposite = {State.EXISTS: State.MISSING, State.MISSING: State.EXISTS}
        return {s for s, state in agreed.items() if package.state(s) is opposite[state]}

    versions = _between(releases.versions) if agreed else []
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(zip(versions, pool.map(differing, versions), strict=True))
    result.between[releases.name] = [v for v, found in answers if found is not None]
    for version, found in answers:
        if found is None:
            result.skipped.append((f"{releases.name} {version}", "cannot be read"))
    for symbol, state in agreed.items():
        where = [v for v, found in answers if found and symbol in found]
        if not where:
            continue
        finding = Finding(
            releases.name,
            releases.declared,
            symbol,
            "gap" if state is State.EXISTS else "passing",
            where[0] if state is State.EXISTS else releases.versions[0],
            releases.versions[-1] if state is State.EXISTS else where[0],
            None,
            by_symbol[symbol],
        )
        finding.where = where
        result.findings.append(finding)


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


def _compare(releases: Releases, symbol: Any, usages: list[Usage]) -> Finding | None:
    floor, newest = releases.versions[0], releases.versions[-1]
    states = releases.package(floor).state(symbol), releases.package(newest).state(symbol)
    if states == (State.MISSING, State.EXISTS) and not releases.pinned:
        kind, broken, works = "too-new", floor, newest
    elif states == (State.EXISTS, State.MISSING):
        kind, broken, works = "removed", newest, floor
    else:
        return None
    finding = Finding(releases.name, releases.declared, symbol, kind, broken, works, None, usages)
    finding.pinned = releases.pinned
    if is_call(symbol):
        finding.reason = _reason(releases, broken, symbol)
    return finding


def is_call(symbol: Any) -> bool:
    return isinstance(symbol.keyword, Call)


def is_quiet(symbol: Any) -> bool:
    """Whether it is only reported if it is certain, as it often is not."""
    return is_call(symbol) or bool(getattr(symbol, "member", None) and hasattr(symbol, "specifier"))


def _reason(releases: Releases, version: Any, symbol: Any) -> str:
    package = releases.package(version)
    return package.problem(symbol) if isinstance(package, Package) else ""


def _without_consequences(findings: list[Finding]) -> list[Finding]:
    """If ``pkg.a`` is missing, do not also report ``pkg.a.b`` or ``pkg.a(x=)``."""
    paths = {(f.kind, f.symbol.path) for f in findings if not f.symbol.keyword}
    named = {
        (f.kind, f.symbol.path, f.symbol.keyword)
        for f in findings
        if isinstance(f.symbol.keyword, str)
    }

    def is_root(finding: Finding) -> bool:
        path = finding.symbol.path
        if is_call(finding.symbol) and any(
            (finding.kind, path, name) in named for name in finding.symbol.keyword.names
        ):
            return False
        shortest = len(path) if finding.symbol.keyword else len(path) - 1
        return not any((finding.kind, path[:i]) in paths for i in range(1, shortest + 1))

    # `import a.b` and `from a import b` are different lookups of the same thing.
    merged: dict[tuple[str, str, str], Finding] = {}
    for finding in filter(is_root, findings):
        known = merged.setdefault((finding.kind, str(finding.symbol), finding.reason), finding)
        if known is not finding:
            known.usages = sorted({*known.usages, *finding.usages}, key=_position)
    return list(merged.values())


def _position(usage: Usage) -> tuple[Path, int, int, int, bool]:
    return usage.path, usage.cell, usage.line, usage.column, usage.guarded


def _locate(releases: Releases, finding: Finding) -> None:
    """Bisect for the release that added or removed the symbol."""
    versions = releases.versions
    before = State.MISSING if finding.kind == "too-new" else State.EXISTS
    after = State.EXISTS if finding.kind == "too-new" else State.MISSING
    states: dict[int, State] = {}

    def state(position: int) -> State:
        if position not in states:
            try:
                package = releases.package(versions[position])
                states[position] = package.state(finding.symbol)
            except (PackageIndexError, ArchiveError):
                states[position] = State.UNKNOWN
        return states[position]

    low, high = 0, len(versions) - 1
    while high - low > 1:
        # If the release in the middle cannot be read, try those next to it.
        nearby = sorted(range(low + 1, high), key=lambda i: abs(2 * i - low - high))
        middle = None
        for position in nearby:
            if position not in states and len(states) >= MAX_LOCATE:
                break
            if state(position) in (before, after):
                middle = position
                break
        if middle is None:
            break
        if state(middle) is before:
            low = middle
        else:
            high = middle
    if high - low == 1:
        finding.boundary = versions[high]
    if high - low <= MAX_UNCLEAR and finding.kind == "too-new":
        finding.floor = versions[high]
        finding.is_far = versions[low + 1].release[0] != versions[high].release[0]


def suggested_floors(result: Result) -> dict[str, Any]:
    """The lowest version that satisfies every located ``too-new`` finding."""
    floors: dict[str, Any] = {}
    unknown = set()
    for finding in result.findings:
        if finding.kind != "too-new":
            continue
        if finding.floor is None or finding.is_far:
            unknown.add(finding.package)
        else:
            current = floors.get(finding.package, finding.floor)
            floors[finding.package] = max(current, finding.floor)
    return {name: v for name, v in floors.items() if name not in unknown}
