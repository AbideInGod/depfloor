"""Compare what a Dart project uses with both ends of each range."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from ..api import ArchiveError, State
from ..check import Loaded, Result, compare
from ..index import PackageIndexError, TooLargeError
from ..upgrade import Upgrade
from ..usage import Usage
from .package import TYPES, DartPackage, DartSymbol, resolve_uri
from .project import DartDependency, DartProject
from .registry import PubRegistry
from .sdk import provides
from .source import Combinator, Directive, passes
from .usage import DartFile, Use, read_file
from .version import Constraint, DartVersion, runs_on

MAX_EXPORTS = 5_000  # files of the project that pass on names, for one import


class DartReleases(Loaded[DartVersion, DartPackage]):
    """The versions of one dependency that its declared range allows."""

    def __init__(
        self,
        dependency: DartDependency,
        registry: PubRegistry,
        sdk: Constraint | None = None,
        upgrade: Upgrade | None = None,
    ) -> None:
        super().__init__()
        self.pinned = upgrade is not None
        self.name = dependency.name
        self.declared = dependency.declared
        self.registry = registry
        # Without those that pub never picks, as they are for other versions of Dart.
        self.archives = {
            v: r for v, r in registry.releases(dependency.name).items() if runs_on(r.sdk, sdk)
        }
        self.versions = dependency.constraint.filter(self.archives)
        if upgrade and self.versions:
            self.versions = upgrade.choose(self.name, self.versions, self.archives)

    def load(self, version: DartVersion) -> DartPackage:
        return self.registry.package(self.name, self.archives[version])

    def may_have(self, symbol: DartSymbol) -> bool:
        return symbol.package == self.name

    def states(self, symbol: DartSymbol) -> set[State]:
        return {self.package(v).state(symbol) for v in (self.versions[0], self.versions[-1])}

    def kinds(self, symbol: DartSymbol) -> set[str]:
        return {self.package(v).kind(symbol) for v in (self.versions[0], self.versions[-1])}


@dataclass
class _Source:
    """What an import gives a file: a library of a package, or something that is not read."""

    package: str = ""  # empty if its names are not known
    library: str = ""
    combinators: tuple[Combinator, ...] = ()


class _Resolver:
    """Finds out which package a name comes from."""

    def __init__(self, project: DartProject, files: dict[Path, DartFile]) -> None:
        self.project = project
        self.files = files
        self.by_place = {f.relative_to(project.root).as_posix(): f for f in files}
        self.known = {d.name for d in project.dependencies}
        self.declared = {n for f in files.values() for n in f.unit.names}
        self.ready: dict[str, DartReleases] = {}
        self._exports: dict[Path, list[_Source]] = {}
        self._chosen: dict[tuple[str, tuple[tuple[str, str], ...], bool], DartSymbol | None] = {}
        self.owners = self._owners()

    def _owners(self) -> dict[Path, Path]:
        """The library of each part."""
        found = {}
        for path, file in self.files.items():
            for uri in file.unit.parts:
                if part := self._own(uri, path):
                    found[part] = path
        return found

    def _own(self, uri: str | None, origin: Path) -> Path | None:
        place = origin.relative_to(self.project.root).as_posix()
        target = resolve_uri(uri, place, self.project.name)
        return self.by_place.get(target[1]) if target and target[0] == self.project.name else None

    def _sources(self, directive: Directive, origin: Path) -> list[_Source]:
        place = origin.relative_to(self.project.root).as_posix()
        target = resolve_uri(directive.uris[0], place, self.project.name)
        if target is None or len(directive.uris) > 1:
            return [_Source(combinators=directive.combinators)]
        package, path = target
        if package == self.project.name:
            own = self.by_place.get(path)
            if own is None:
                return [_Source(combinators=directive.combinators)]
            return [
                _Source(s.package, s.library, s.combinators + directive.combinators)
                for s in self.passed_on(own)
            ]
        if package != "dart:" and not path.startswith("lib/"):
            return [_Source(combinators=directive.combinators)]
        return [_Source(package, path.removeprefix("lib/"), directive.combinators)]

    def passed_on(self, path: Path) -> list[_Source]:
        """The libraries of others that a file of the project exports."""
        if path not in self._exports:
            found = self._exports[path] = []
            waiting: list[tuple[Path, tuple[Combinator, ...]]] = [(path, ())]
            seen = {path}
            while waiting and len(seen) < MAX_EXPORTS:
                origin, combinators = waiting.pop()
                unit = self.files[origin].unit
                if not unit.clear:
                    found.append(_Source())
                for directive in unit.directives:
                    if directive.kind != "export":
                        continue
                    passed = directive.combinators + combinators
                    for uri in directive.uris:
                        own = self._own(uri, origin)
                        if own is None:
                            single = Directive("export", [uri], combinators=passed)
                            place = origin.relative_to(self.project.root).as_posix()
                            target = resolve_uri(uri, place, self.project.name)
                            missing = target is None or target[0] == self.project.name
                            found += (
                                [_Source(combinators=passed)]
                                if missing
                                else self._sources(single, origin)
                            )
                        elif own not in seen:
                            seen.add(own)
                            waiting.append((own, passed))
        return self._exports[path]

    def directives(self, path: Path) -> Iterator[tuple[Directive, DartFile]]:
        """Those that apply in a file; a part has those of its library, too."""
        seen: set[Path] = set()
        current: Path | None = path
        while current is not None and current not in seen:
            seen.add(current)
            file = self.files[current]
            for directive in file.unit.directives:
                yield directive, file
            current = self.owners.get(current)

    def imports(self, path: Path) -> dict[str, list[_Source]]:
        found: dict[str, list[_Source]] = defaultdict(list)
        for directive, file in self.directives(path):
            if directive.kind == "import":
                found[directive.prefix] += self._sources(directive, file.path)
        for prefix, sources in found.items():
            if len(sources) > MAX_EXPORTS:
                found[prefix] = [_Source()]
        found[""].append(_Source("dart:", "core"))
        return dict(found)

    def named(self, file: DartFile) -> Iterator[tuple[DartSymbol, int]]:
        """The libraries of packages, and what the file explicitly asks them for."""
        place = file.path.relative_to(self.project.root).as_posix()
        for directive in [] if file.is_generated else file.unit.directives:
            for uri in directive.uris:
                target = resolve_uri(uri, place, self.project.name)
                if target is None or target[0] not in self.known or target[0] == self.project.name:
                    continue
                library = target[1].removeprefix("lib/")
                yield DartSymbol(target[0], library), directive.position
                if len(directive.uris) == 1:
                    for name, index in directive.shown:
                        if not name.startswith("_") and passes(name, directive.combinators):
                            yield DartSymbol(target[0], library, name), index

    def provider(self, name: str, sources: list[_Source]) -> DartSymbol | None:
        """The library that surely provides ``name``, at one end of its range at least."""
        possible: list[tuple[str, str]] = []
        unclear = False
        for source in sources:
            if not passes(name, source.combinators):
                continue
            shown = any(c.shows for c in source.combinators)
            if source.package == "dart:":
                known = provides(source.library, name)
                if known or (known is None and shown):
                    return None
                unclear |= known is None
            elif source.package in self.ready:
                if (source.package, source.library) not in possible:
                    possible.append((source.package, source.library))
            elif shown:
                return None
            else:
                unclear = True
        key = name, tuple(possible), unclear
        if key not in self._chosen:
            self._chosen[key] = self._choose(name, possible, unclear)
        return self._chosen[key]

    def _choose(
        self, name: str, possible: list[tuple[str, str]], unclear: bool
    ) -> DartSymbol | None:
        symbols = [DartSymbol(package, library, name) for package, library in possible]
        states = {s: self.ready[s.package].states(s) for s in symbols}
        for symbol in symbols:
            if states[symbol] == {State.EXISTS}:
                return symbol
        maybe = [s for s in symbols if states[s] != {State.MISSING}]
        if len(maybe) != 1 or (unclear and State.EXISTS not in states[maybe[0]]):
            return None
        releases = self.ready[maybe[0].package]
        if unclear and not releases.pinned:
            # The newest release may lack it because Flutter has it now, and so it is Flutter's.
            newest = releases.package(releases.versions[-1])
            if newest.state(maybe[0]) is not State.EXISTS:
                return None
        return maybe[0]

    def symbols(
        self, use: Use, imports: dict[str, list[_Source]]
    ) -> Iterator[tuple[DartSymbol, int]]:
        if use.prefix:
            if use.prefix not in imports:
                return
        elif use.name in self.declared or use.name in imports:
            return
        symbol = self.provider(use.name, imports[use.prefix])
        if symbol is None:
            return
        yield symbol, use.index
        releases = self.ready[symbol.package]
        kinds = releases.kinds(symbol)
        member = ""
        if use.member and use.member != "new":
            if not kinds & TYPES or use.member.startswith("_"):
                return
            member = use.member
            yield DartSymbol(symbol.package, symbol.library, symbol.name, member), use.member_index
        for keyword, index in use.keywords:
            owner = DartSymbol(symbol.package, symbol.library, symbol.name, member, keyword)
            # Only if the parameters are known at one end; often it calls what is in a variable.
            if State.EXISTS in releases.states(owner):
                yield owner, index


def check(
    project: DartProject,
    registry: PubRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    result = Result(skipped=list(project.skipped))
    files: dict[Path, DartFile] = {}
    for path in project.sources:
        try:
            files[path] = read_file(path)
        except (OSError, RecursionError, MemoryError) as exc:
            result.unparsed.append((path, str(exc)))
    dependencies = [d for d in project.dependencies if d.name not in project.ignore]
    resolver = _Resolver(project, files)
    resolver.known = {d.name for d in dependencies}
    explicit = [(s, f, i) for f in files.values() for s, i in resolver.named(f)]
    used = {s.package for s, f, i in explicit if not f.places[i][2]}

    def load(dependency: DartDependency) -> DartReleases | Exception | str | None:
        if dependency.name not in used:
            return None
        if not dependency.constraint.has_floor and not upgrade:
            return "no lower bound declared"
        try:
            releases = DartReleases(dependency, registry, project.sdk, upgrade)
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
        upgrade.require(d.name for d in dependencies)
    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(load, dependencies))
    ready = result.sort(zip((d.name for d in dependencies), loaded, strict=True))
    resolver.ready = {r.name: r for r in ready if isinstance(r, DartReleases)}

    by_symbol: dict[DartSymbol, list[Usage]] = defaultdict(list)

    def add(symbol: DartSymbol, file: DartFile, index: int) -> None:
        names = f"{symbol.package}.{symbol.name}", f"{symbol.package}.{symbol.name}.{symbol.member}"
        if symbol.package in resolver.ready and not project.ignore & set(names):
            by_symbol[symbol].append(Usage(symbol, file.path, *file.places[index]))

    for symbol, file, index in explicit:
        add(symbol, file, index)
    for file in files.values():
        if file.uses:
            imports = resolver.imports(file.path)
            for use in file.uses:
                for symbol, index in resolver.symbols(use, imports):
                    add(symbol, file, index)
    compare(by_symbol, ready, result, project.ignore, locate, between)
    result.only(upgrade)
    return result
